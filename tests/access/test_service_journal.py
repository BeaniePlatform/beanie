"""DataService journaling: lifecycle, failure modes, value-free detail, and bounds.

Every real write opens a pending journal entry first and closes it after the
write; dry runs and refused requests write no entry; an unwritable journal
prevents every write; journal details keep field names and shape only, never
values, and stay bounded in size.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import (
    ExternalError,
    JournalError,
    MalformedQueryError,
    PolicyError,
)
from beanie.platform.access._account_log import log_change, operator_logger
from beanie.platform.access._audit import AuditSink, MemoryAudit
from beanie.platform.access._journal import Actor, Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

SERVICE = "_beanie_admin"
SECRET = "4111-top-secret"


class Order(Document):
    n: int = 0
    state: str = ""
    card: str = ""
    note: str = ""

    class Settings:
        name = "orders"
        use_soft_delete = True


class Dupe(Document):
    id: int

    class Settings:
        name = "dupes"


MODELS: dict[str, type[Document]] = {"orders": Order, "dupes": Dupe}


def _service(
    db: AsyncDatabase[Any],
    *,
    audit: AuditSink | None = None,
) -> DataService:
    policy = Policy(mode=Mode.FULL, allow_hard_delete=True)
    return DataService(
        db,
        policy,
        journal=Journal(db),
        audit=audit,
        user="ann",
        actor=Actor(via="mcp", token="laptop"),
        models=MODELS,
    )


async def _entries(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        row
        async for row in db[journal_collection(SERVICE)].find(
            {"security": False}
        )
    ]


@asynccontextmanager
async def _failpoint_orders(
    prefix: str,
) -> AsyncIterator[tuple[AsyncMongoClient[Any], AsyncDatabase[Any]]]:
    name = unique_database_name(prefix)
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await init_on(db, *MODELS.values())
            await db["orders"].insert_many(
                [{"n": 1, "state": "new"}, {"n": 2, "state": "new"}]
            )
            yield client, db
        finally:
            await client.drop_database(name)


@pytest.fixture
async def orders() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_sjrn") as db:
        await init_on(db, *MODELS.values())
        await db["orders"].insert_many(
            [{"n": 1, "state": "new"}, {"n": 2, "state": "new"}]
        )
        yield db


async def test_an_update_writes_its_entry_first_and_closes_it(
    orders: AsyncDatabase[Any],
) -> None:
    done = await _service(orders).update(
        "orders", {"n": 1}, {"$set": {"state": "paid"}}
    )
    assert done.affected == 1
    (row,) = await _entries(orders)
    assert row["action"] == "update"
    assert row["collection"] == "orders"
    assert (row["user"], row["via"], row["token"]) == ("ann", "mcp", "laptop")
    assert row["status"] == "done"
    assert row["affected"] == 1
    assert row["doc_ids"] == done.ids


async def test_an_insert_records_the_ids_it_made(
    orders: AsyncDatabase[Any],
) -> None:
    done = await _service(orders).insert("orders", [{"n": 3}, {"n": 4}])
    (row,) = await _entries(orders)
    assert row["action"] == "insert"
    assert row["status"] == "done"
    assert row["doc_ids"] == done.ids
    assert row["doc_total"] == 2


async def test_a_delete_and_a_hard_delete_have_their_own_actions(
    orders: AsyncDatabase[Any],
) -> None:
    soft = _service(orders)
    await soft.delete("orders", {"n": 1})
    await soft.delete("orders", {"n": 2}, hard=True)
    actions = sorted(row["action"] for row in await _entries(orders))
    assert actions == ["delete", "hard_delete"]


async def test_a_dry_run_and_a_refused_request_write_no_entry(
    orders: AsyncDatabase[Any],
) -> None:
    guarded = _service(orders)
    await guarded.update(
        "orders", {"n": 1}, {"$set": {"state": "x"}}, dry_run=True
    )
    with pytest.raises(PolicyError, match="orders") as refused:
        await DataService(
            orders,
            Policy(mode=Mode.READ_ONLY),
            journal=Journal(orders),
            models=MODELS,
        ).update("orders", {"n": 1}, {"$set": {"state": "x"}})
    assert refused.value.beanie_hint is not None
    assert await _entries(orders) == []


async def test_an_unwritable_journal_means_no_change_for_every_write() -> None:
    async with _failpoint_orders("acc_sjrn_unw") as (client, db):
        guarded = _service(db)
        async with failpoint(
            client,
            data={"failCommands": ["createIndexes"], "errorCode": 13},
        ):
            for call in (
                guarded.update("orders", {"n": 1}, {"$set": {"state": "x"}}),
                guarded.insert("orders", [{"n": 9}]),
                guarded.delete("orders", {"n": 1}),
                guarded.delete("orders", {"n": 1}, hard=True),
            ):
                with pytest.raises(
                    JournalError, match="nothing was changed"
                ) as refused:
                    await call
                assert refused.value.beanie_hint is not None
                assert SERVICE in refused.value.beanie_hint
        assert await db["orders"].count_documents({"state": "x"}) == 0
        assert await db["orders"].count_documents({"n": 9}) == 0
        assert (
            await db["orders"].count_documents(
                {"_deleted_at": {"$exists": True}}
            )
            == 0
        )


async def test_an_insert_that_fails_half_way_records_what_it_wrote(
    orders: AsyncDatabase[Any],
) -> None:
    guarded = _service(orders)
    await orders["dupes"].insert_one({"_id": 1})
    with pytest.raises(ExternalError) as failed:
        await guarded.insert(
            "dupes", [{"_id": 2}, {"_id": 3}, {"_id": 1}, {"_id": 4}]
        )
    assert str(failed.value)
    assert failed.value.beanie_hint is not None
    (row,) = [r for r in await _entries(orders) if r["collection"] == "dupes"]
    assert row["status"] == "failed"
    assert row["affected"] == 2
    assert sorted(row["doc_ids"]) == [2, 3]
    assert "BulkWriteDriverError" in row["error"]


async def test_a_single_update_that_fails_closes_its_entry_as_failed() -> None:
    async with _failpoint_orders("acc_sjrn_one") as (client, db):
        guarded = _service(db)
        async with failpoint(
            client,
            mode={"times": 1},
            data={"failCommands": ["update"], "errorCode": 13},
        ):
            with pytest.raises(ExternalError) as failed:
                await guarded.update(
                    "orders", {"n": 1}, {"$set": {"state": "x"}}
                )
            assert str(failed.value)
            assert failed.value.beanie_hint is not None
        (row,) = await _entries(db)
        assert row["status"] == "failed"


async def test_a_many_update_that_breaks_off_is_unknown_not_plain_failed() -> (
    None
):
    async with _failpoint_orders("acc_sjrn_many") as (client, db):
        guarded = _service(db)
        async with failpoint(
            client,
            mode={"times": 1},
            data={"failCommands": ["update"], "errorCode": 13},
        ):
            with pytest.raises(ExternalError) as failed:
                await guarded.update(
                    "orders",
                    {"n": {"$gte": 1}},
                    {"$set": {"state": "x"}},
                    many=True,
                    expected_count=2,
                )
            assert str(failed.value)
            assert failed.value.beanie_hint is not None
        (row,) = await _entries(db)
        assert row["status"] == "failed_partial_unknown"
        assert "some rows may have changed" in row["detail"]["note"]


async def test_an_update_entry_names_the_fields_and_keeps_no_value() -> None:
    async with scratch_database("acc_sjrn_upd_nv") as db:
        await init_on(db, *MODELS.values())
        await db["orders"].insert_one(
            {"_id": 1, "n": 1, "card": SECRET, "note": "x"}
        )
        audit = MemoryAudit()
        await _service(db, audit=audit).update(
            "orders", {"card": SECRET}, {"$set": {"note": "new-note", "n": 7}}
        )
        (row,) = await _entries(db)
        text = str(row["detail"])
        assert SECRET not in text
        assert "new-note" not in text
        for name in ("card", "note", "n", "$set"):
            assert name in text
        assert SECRET not in str(audit.events[-1].to_dict())
        assert "new-note" not in str(audit.events[-1].to_dict())


async def test_a_delete_entry_names_the_filter_fields_only() -> None:
    async with scratch_database("acc_sjrn_del_nv") as db:
        await init_on(db, *MODELS.values())
        await db["orders"].insert_one(
            {"_id": 1, "n": 1, "card": SECRET, "note": "x"}
        )
        await _service(db, audit=MemoryAudit()).delete(
            "orders", {"card": SECRET}, hard=True
        )
        (row,) = await _entries(db)
        assert SECRET not in str(row["detail"])
        assert "card" in str(row["detail"])


@pytest.mark.parametrize(
    "detail",
    [
        {
            "pipeline": [
                {"$replaceRoot": {"newRoot": {"profile": {"token": "S3CR3T"}}}}
            ]
        },
        {
            "pipeline": [
                {
                    "$merge": {
                        "into": "x",
                        "whenMatched": [
                            {"$set": {"profile": {"token": "S3CR3T"}}}
                        ],
                    }
                }
            ]
        },
        {
            "pipeline": [
                {
                    "$lookup": {
                        "from": "u",
                        "pipeline": [{"$set": {"profile.token": "S3CR3T"}}],
                        "as": "j",
                    }
                }
            ]
        },
        {
            "pipeline": [
                {
                    "$lookup": {
                        "from": "u",
                        "let": {"profile": {"token": "S3CR3T"}},
                        "pipeline": [],
                        "as": "j",
                    }
                }
            ]
        },
        {
            "pipeline": [
                {"$facet": {"a": [{"$set": {"profile": {"token": "S3CR3T"}}}]}}
            ]
        },
        {"update": {"$set": {"profile": {"token": "S3CR3T"}}}},
        {"update": {"$set": {"profile.token": "S3CR3T"}}},
        {"filter": {"$and": [{"profile": {"token": "S3CR3T"}}]}},
    ],
    ids=[
        "newRoot",
        "whenMatched",
        "lookup-pipeline",
        "let",
        "facet",
        "set-parent",
        "set-dotted",
        "and",
    ],
)
async def test_the_detail_holds_no_value_under_any_option_key(
    orders: AsyncDatabase[Any], detail: dict[str, Any]
) -> None:
    guarded = DataService(
        orders,
        Policy(mode=Mode.FULL),
        journal=Journal(orders),
        models=MODELS,
    )
    await guarded._journaled(
        "update",
        "orders",
        [],
        detail,
        lambda: asyncio.sleep(0),
        lambda _: (0, None),
    )
    (row,) = await _entries(orders)
    assert "S3CR3T" not in str(row)
    assert "token" in str(row["detail"])


async def test_the_detail_is_bounded(orders: AsyncDatabase[Any]) -> None:
    guarded = _service(orders)
    big = "x" * 2_000_000
    await guarded._journaled(
        "update",
        "orders",
        [],
        {
            "update": {"$set": {"a": big, **{f"k{i}": i for i in range(500)}}},
            "filter": {"n": list(range(5000))},
        },
        lambda: asyncio.sleep(0),
        lambda _: (0, None),
    )
    (row,) = await _entries(orders)
    assert len(str(row)) < 100_000
    assert row["detail"]["update"]["$set"]["a"] == "..."
    assert "more" in str(row["detail"])


async def test_a_big_update_is_not_refused_because_of_its_journal(
    orders: AsyncDatabase[Any],
) -> None:
    guarded = _service(orders)
    done = await guarded.update(
        "orders", {"n": 1}, {"$set": {"note": "y" * 9_000_000}}
    )
    assert done.affected == 1
    (row,) = await _entries(orders)
    assert row["status"] == "done"


async def test_audit_saved_records_service_actor_door_and_token(
    orders: AsyncDatabase[Any],
) -> None:
    guarded = _service(orders)

    await guarded.audit_saved(
        "saved_save",
        "orders",
        {"name": "open_orders", "collection": "orders", "overwrite": False},
        lambda: asyncio.sleep(0),
    )
    (row,) = await _entries(orders)
    assert row["action"] == "saved_save"
    assert row["collection"] == "orders"
    assert (row["user"], row["via"], row["token"]) == ("ann", "mcp", "laptop")
    assert row["status"] == "done"
    assert row["affected"] == 1
    assert row["detail"] == {
        "name": "open_orders",
        "collection": "orders",
        "overwrite": False,
    }


async def test_audit_saved_closes_failed_entry_with_error_and_preserves_door_and_token(
    orders: AsyncDatabase[Any],
) -> None:
    guarded = _service(orders)

    async def broken() -> None:
        await asyncio.sleep(0)
        raise MalformedQueryError("bad pipeline", hint="Fix the stages.")

    with pytest.raises(MalformedQueryError, match="bad pipeline"):
        await guarded.audit_saved(
            "saved_save",
            "orders",
            {"name": "broken_q", "collection": "orders", "overwrite": False},
            broken,
        )

    (row,) = await _entries(orders)
    assert row["action"] == "saved_save"
    assert (row["user"], row["via"], row["token"]) == ("ann", "mcp", "laptop")
    assert row["status"] == "failed"
    assert row["affected"] == 0
    assert "bad pipeline" in row["error"]
    assert "Fix the stages." in row["error"]


async def test_audit_saved_is_fail_closed_when_journal_cannot_be_written() -> (
    None
):
    async with _failpoint_orders("acc_saved_jfail") as (client, db):
        guarded = _service(db)
        ran = False

        async def write() -> None:
            nonlocal ran
            await asyncio.sleep(0)
            ran = True

        async with failpoint(
            client,
            data={
                "failCommands": ["createIndexes"],
                "errorCode": 13,
                "errmsg": "not authorized",
            },
        ):
            with pytest.raises(JournalError) as raised:
                await guarded.audit_saved(
                    "saved_save",
                    "orders",
                    {"name": "q1", "collection": "orders", "overwrite": False},
                    write,
                )
        assert not ran
        assert "the edit log cannot be written, so nothing was changed" in str(
            raised.value
        )
        assert raised.value.beanie_hint
        assert "the right to write" in raised.value.beanie_hint


async def test_operator_logger_records_cli_door_while_log_change_keeps_panel(
    orders: AsyncDatabase[Any],
) -> None:
    journal = Journal(orders)
    await log_change(
        journal,
        user="root",
        action="user_add",
        detail={"target": "bob", "before": None, "after": ["ed"]},
        change=lambda: asyncio.sleep(0),
    )
    log = operator_logger(journal)
    await log(
        "user_add",
        {"target": "ann", "before": None, "after": ["ed"]},
        lambda: asyncio.sleep(0),
    )
    rows = [
        row
        async for row in orders[journal_collection(SERVICE)]
        .find({"security": True})
        .sort("_id", 1)
    ]
    assert len(rows) == 2
    panel_row, cli_row = rows
    assert (panel_row["user"], panel_row["via"], panel_row["token"]) == (
        "root",
        "panel",
        None,
    )
    assert panel_row["security"] is True
    assert panel_row["status"] == "done"

    assert cli_row["action"] == "user_add"
    assert (cli_row["user"], cli_row["via"], cli_row["token"]) == (
        None,
        "cli",
        None,
    )
    assert cli_row["security"] is True
    assert cli_row["status"] == "done"
    assert cli_row["detail"] == {
        "target": "ann",
        "before": None,
        "after": ["ed"],
        "by": "command line",
    }

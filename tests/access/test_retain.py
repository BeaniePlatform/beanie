"""`history retain`: applying a retention TTL to existing journal entries,
dry-run counting, confirmation prompts, per-model overrides, journal audit
entries, and recovery from server-side write failures using real failpoints.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie.exceptions import AccessError, JournalError
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._retain import BATCH, retain
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

STORE = journal_collection("_beanie_admin")
NOW = dt.datetime.now(dt.UTC)


def _entry(
    collection: str,
    days_ago: int,
    expires: dt.datetime | None = None,
    action: str = "update",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "security": False,
        "action": action,
        "collection": collection,
        "at": NOW - dt.timedelta(days=days_ago),
    }
    if expires is not None:
        row["expires_at"] = expires
    return row


async def _seed(db: AsyncDatabase[Any], *rows: dict[str, Any]) -> None:
    await db[STORE].insert_many(list(rows))


async def _by_action(db: AsyncDatabase[Any]) -> dict[str, dict[str, Any]]:
    return {
        r["action"]: r
        async for r in db[STORE].find({"security": False})
        if r["action"] != "history_retain"
    }


def _span(row: dict[str, Any]) -> dt.timedelta:
    result: dt.timedelta = row["expires_at"] - row["at"]
    return result


async def test_stamping_sets_at_plus_ttl_and_replaces_a_value() -> None:
    async with scratch_database("acc_ret_stamp") as db:
        old = NOW + dt.timedelta(days=500)
        await _seed(
            db,
            _entry("a", 1, action="none"),
            _entry("a", 2, expires=old, action="has"),
        )
        report = await retain(db, dt.timedelta(days=90), confirm=None)
        rows = await _by_action(db)
        assert _span(rows["none"]) == dt.timedelta(days=90)
        assert _span(rows["has"]) == dt.timedelta(days=90)
        assert (report.matched, report.stamped, report.unchanged) == (2, 2, 0)


async def test_off_removes_the_expiry() -> None:
    async with scratch_database("acc_ret_off") as db:
        await _seed(
            db,
            _entry("a", 1, expires=NOW + dt.timedelta(days=5), action="x"),
            _entry("a", 1, action="y"),
        )
        report = await retain(db, None)
        rows = await _by_action(db)
        assert rows["x"].get("expires_at") is None
        assert report.stamped == 1
        assert report.unchanged == 1


async def test_only_missing_leaves_entries_that_have_a_value() -> None:
    async with scratch_database("acc_ret_miss") as db:
        mine = NOW + dt.timedelta(days=500)
        await _seed(
            db,
            _entry("a", 1, expires=mine, action="has"),
            _entry("a", 1, action="none"),
        )
        await retain(db, dt.timedelta(days=90), only_missing=True)
        rows = await _by_action(db)
        assert rows["has"]["expires_at"].replace(tzinfo=None) == mine.replace(
            tzinfo=None, microsecond=mine.microsecond // 1000 * 1000
        )
        assert _span(rows["none"]) == dt.timedelta(days=90)


async def test_a_dry_run_counts_and_changes_nothing() -> None:
    async with scratch_database("acc_ret_dry") as db:
        await _seed(db, _entry("a", 400, action="old"), _entry("a", 1))
        report = await retain(db, dt.timedelta(days=90), dry_run=True)
        assert report.dry_run
        assert (report.matched, report.stamped, report.delete_now) == (2, 2, 1)
        assert (
            await db[STORE].count_documents({"expires_at": {"$ne": None}}) == 0
        )
        assert (
            await db[STORE].count_documents({"action": "history_retain"}) == 0
        )


async def test_deleting_entries_needs_the_confirmation() -> None:
    async with scratch_database("acc_ret_conf") as db:
        await _seed(db, _entry("a", 400, action="old"))
        with pytest.raises(AccessError, match="1 entries") as found:
            await retain(db, dt.timedelta(days=90))
        assert found.value.beanie_hint is not None
        assert "--yes" in found.value.beanie_hint
        assert (
            await db[STORE].count_documents({"expires_at": {"$ne": None}}) == 0
        )
        asked: list[int] = []

        def _confirm(count: int) -> bool:
            asked.append(count)
            return True

        report = await retain(db, dt.timedelta(days=90), confirm=_confirm)
        assert asked == [1]
        assert (report.matched, report.stamped, report.delete_now) == (1, 1, 1)
        audit_row = await db[STORE].find_one({"action": "history_retain"})
        assert audit_row is not None
        assert audit_row["status"] == "done"
        assert audit_row["affected"] == 1
        # The stamped expires_at is 310 days in the past and the TTL index is
        # now active; MongoDB's background TTL monitor may sweep the document
        # before this read. If it is still present, its expiry must be stamped.
        rows = await _by_action(db)
        if "old" in rows:
            assert rows["old"].get("expires_at") is not None
            assert _span(rows["old"]) == dt.timedelta(days=90)


async def test_a_refused_confirmation_changes_nothing() -> None:
    async with scratch_database("acc_ret_ref") as db:
        await _seed(db, _entry("a", 400))
        with pytest.raises(AccessError, match="1 entries") as refused:
            await retain(db, dt.timedelta(days=90), confirm=lambda n: False)
        assert refused.value.beanie_hint is not None
        assert "--yes" in refused.value.beanie_hint
        assert (
            await db[STORE].count_documents({"expires_at": {"$ne": None}}) == 0
        )
        assert (
            await db[STORE].count_documents({"action": "history_retain"}) == 0
        )


async def test_a_model_with_its_own_value_is_skipped_unless_named() -> None:
    async with scratch_database("acc_ret_own") as db:
        await _seed(
            db,
            _entry("payments", 1, action="pay"),
            _entry("orders", 1, action="ord"),
        )
        report = await retain(db, dt.timedelta(days=90), own={"payments"})
        rows = await _by_action(db)
        assert rows["pay"].get("expires_at") is None
        assert _span(rows["ord"]) == dt.timedelta(days=90)
        assert report.skipped == 1
        assert report.skipped_collections == ["payments"]
        await retain(
            db,
            dt.timedelta(days=7),
            own={"payments"},
            collections=["payments"],
        )
        assert _span((await _by_action(db))["pay"]) == dt.timedelta(days=7)
        assert _span((await _by_action(db))["ord"]) == dt.timedelta(days=90)


async def test_the_run_writes_its_own_entry_first() -> None:
    async with scratch_database("acc_ret_run") as db:
        await _seed(db, _entry("a", 1))
        await retain(db, dt.timedelta(days=90), operator="ops")
        row = await db[STORE].find_one({"action": "history_retain"})
        assert row is not None
        assert (row["user"], row["via"], row["status"]) == (
            "ops",
            "cli",
            "done",
        )
        assert row["detail"]["ttl"] == "90d"
        assert row["detail"]["stamped"] == 1
        assert row["affected"] == 1
        assert row.get("expires_at") is None


async def test_the_entry_of_the_run_names_the_skipped_collections() -> None:
    async with scratch_database("acc_ret_skip") as db:
        await _seed(
            db,
            _entry("payments", 1, action="pay"),
            _entry("audit", 1, action="aud"),
            _entry("billing", 1, action="bil"),
            _entry("zeta", 1, action="zet"),
            _entry("orders", 1, action="ord"),
        )
        await retain(
            db,
            dt.timedelta(days=90),
            own=["zeta", "payments", "audit", "billing"],
        )
        row = await db[STORE].find_one({"action": "history_retain"})
        assert row is not None
        assert row["detail"]["skipped"] == 4
        assert row["detail"]["skipped_collections"] == [
            "audit",
            "billing",
            "payments",
            "zeta",
        ]


async def test_an_unwritable_journal_refuses_and_changes_nothing() -> None:
    name = unique_database_name("acc_ret_unw")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await _seed(db, _entry("a", 1))
            async with failpoint(
                client,
                data={"failCommands": ["insert"], "errorCode": 13},
            ):
                with pytest.raises(
                    JournalError, match="the edit log cannot be written"
                ) as refused:
                    await retain(db, dt.timedelta(days=90))
                assert refused.value.beanie_hint is not None
                assert STORE in refused.value.beanie_hint
            assert (
                await db[STORE].count_documents({"expires_at": {"$ne": None}})
                == 0
            )
        finally:
            await client.drop_database(name)


async def test_a_failed_run_marks_its_journal_failed_and_a_second_run_finishes() -> (
    None
):
    name = unique_database_name("acc_ret_fail")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await _seed(
                db, *[_entry("a", 1, action=f"e{i}") for i in range(5)]
            )
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["update"], "errorCode": 2},
            ):
                with pytest.raises(OperationFailure):
                    await retain(db, dt.timedelta(days=90))
            left = await db[STORE].count_documents(
                {"action": {"$regex": "^e"}, "expires_at": None}
            )
            assert left == 5
            failed = await db[STORE].find_one({"action": "history_retain"})
            assert failed is not None
            assert failed["status"] == "failed"
            report = await retain(db, dt.timedelta(days=90))
            # the entry of the broken run is not touched by a later run
            assert report.stamped == 5
            assert (
                await db[STORE].count_documents(
                    {
                        "action": {"$regex": "^e"},
                        "expires_at": None,
                    }
                )
                == 0
            )
        finally:
            await client.drop_database(name)


async def test_a_second_run_finishes_a_partially_stamped_batch() -> None:
    name = unique_database_name("acc_ret_part")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await _seed(
                db,
                *[_entry("a", 1, action=f"e{i}") for i in range(BATCH + 3)],
            )
            async with failpoint(
                client,
                mode={"skip": 1},
                data={"failCommands": ["update"], "errorCode": 2},
            ):
                with pytest.raises(OperationFailure):
                    await retain(db, dt.timedelta(days=90))
            left = await db[STORE].count_documents(
                {"action": {"$regex": "^e"}, "expires_at": None}
            )
            assert left == 3
            report = await retain(db, dt.timedelta(days=90))
            # the entry of the broken run is not touched by a later run
            assert report.stamped == 3
            assert (
                await db[STORE].count_documents(
                    {
                        "action": {"$regex": "^e"},
                        "expires_at": None,
                    }
                )
                == 0
            )
        finally:
            await client.drop_database(name)


async def test_a_run_makes_the_expiry_index_the_server_never_had() -> None:
    async with scratch_database("acc_ret_index") as db:
        await Journal(db).begin(
            action="update", collection="a", doc_ids=[], detail={}
        )
        assert "journal_expiry" not in await db[STORE].index_information()
        await retain(db, dt.timedelta(days=90))
        index = (await db[STORE].index_information())["journal_expiry"]
        assert index["expireAfterSeconds"] == 0


async def test_a_run_that_cannot_make_the_index_stops_with_a_hint() -> None:
    name = unique_database_name("acc_ret_noidx")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await _seed(db, _entry("a", 1))
            async with failpoint(
                client,
                mode={"skip": 1},
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with pytest.raises(JournalError) as refused:
                    await retain(db, dt.timedelta(days=90))
            assert refused.value.beanie_hint is not None
            assert "journal_expiry" in refused.value.beanie_hint
            assert (
                await db[STORE].count_documents({"expires_at": {"$ne": None}})
                == 0
            )
        finally:
            await client.drop_database(name)

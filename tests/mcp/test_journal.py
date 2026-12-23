"""Feature tests for MCP journal activation, local/server history defaults, and fail-closed writes."""

import datetime as dt
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._rights import Right
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import MemoryJournal, journal_collection
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import Session
from tests.support.admin import refuse_edit_log_writes
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.mcp import connected, serving

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp.client.streamable_http")


class Order(Document):
    number: int = 0
    state: str = ""

    class Settings:
        name = "orders"


def _session(db: AsyncDatabase[Any], **options: Any) -> Session:
    return Session(
        db,
        Privileges(),
        cast(Any, MemoryAudit()),
        QueryStore(),
        McpConfig(**options),
    )


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_journal") as db:
        await init_on(db, Order)
        await db["orders"].insert_many([{"number": 1}, {"number": 2}])
        yield db


# -- history toggle defaults --------------------------------------------------


def test_the_local_mode_keeps_its_journal_in_memory_by_default(
    shop: AsyncDatabase[Any],
) -> None:
    assert isinstance(_session(shop, run=RunMode.LOCAL).journal, MemoryJournal)


def test_the_local_mode_may_turn_the_journal_off(
    shop: AsyncDatabase[Any],
) -> None:
    assert _session(shop, run=RunMode.LOCAL, history=False).journal is None


def test_the_server_mode_has_a_journal_by_default(
    shop: AsyncDatabase[Any],
) -> None:
    assert _session(shop, run=RunMode.SERVER).journal is not None


def test_the_server_mode_may_turn_the_journal_off(
    shop: AsyncDatabase[Any],
) -> None:
    assert _session(shop, run=RunMode.SERVER, history=False).journal is None


async def test_the_local_mode_journals_with_owner_none_and_writes_nothing(
    shop: AsyncDatabase[Any],
) -> None:
    found = _session(
        shop, run=RunMode.LOCAL, history=True, history_ttl=dt.timedelta(days=2)
    )
    assert found.journal is not None
    before = await shop.list_collection_names()
    await found.journal.begin(
        action="update", collection="orders", doc_ids=[1], detail={}
    )
    [row] = await found.journal.entries("orders", 1)
    assert row.user is None
    assert row.expires_at is not None
    assert row.expires_at - row.at == dt.timedelta(days=2)
    assert await shop.list_collection_names() == before


# -- server mode journaling ---------------------------------------------------


async def test_a_change_by_an_agent_is_in_the_journal_with_who_and_how(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with serving(
        shop,
        config,
        MemoryAudit(),
        models=[Order],
        store=QueryStore(backing=ServiceBacking(shop)),
    ) as (
        url,
        accounts,
    ):
        editor = AccessRole(
            name="editor",
            mode=Mode.NO_DELETE,
            collections=Collections.ALL,
            rights=frozenset(
                {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT}
            ),
        )
        await accounts.create_role(editor)
        await accounts.create_user("ann", [editor.name])
        secret, _ = await accounts.create_token(
            "ann", "laptop", mode=Mode.NO_DELETE
        )
        async with connected(url, secret) as client:
            answer = await client.call_tool(
                "change",
                {
                    "way": "query",
                    "step": "update",
                    "collection": "orders",
                    "filter": {"number": 1},
                    "update": {"$set": {"state": "paid"}},
                },
            )
    assert not answer.is_error
    rows = [
        r
        async for r in shop[journal_collection(SERVICE_COLLECTION)].find(
            {"security": False}
        )
    ]
    assert len(rows) == 1
    row = rows[0]
    person = (await accounts.get_user("ann")).id
    assert (row["user"], row["via"], row["token"]) == (
        person,
        "mcp",
        "laptop",
    )
    assert row["action"] == "update"
    assert row["status"] == "done"
    assert row["affected"] == 1
    everything = [
        str(r)
        for name in (
            SERVICE_COLLECTION,
            journal_collection(SERVICE_COLLECTION),
        )
        async for r in shop[name].find({})
    ]
    assert not any(secret in text for text in everything)


async def test_a_change_is_refused_when_the_journal_cannot_be_written() -> (
    None
):
    app_name = unique_app_name()
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=app_name
    )
    name = unique_database_name("mcp_jfail")
    db = client[name]
    try:
        await init_on(db, Order)
        await db["orders"].insert_many([{"number": 1}, {"number": 2}])
        config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
        async with serving(db, config, MemoryAudit(), models=[Order]) as (
            url,
            accounts,
        ):
            editor = AccessRole(
                name="editor",
                mode=Mode.NO_DELETE,
                collections=Collections.ALL,
                rights=frozenset(
                    {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT}
                ),
            )
            await accounts.create_role(editor)
            await accounts.create_user("ann", [editor.name])
            secret, _ = await accounts.create_token(
                "ann", "laptop", mode=Mode.NO_DELETE
            )
            async with (
                failpoint(
                    client,
                    data={
                        "failCommands": ["createIndexes"],
                        "errorCode": 13,
                        "errmsg": "not authorized",
                    },
                ),
                connected(url, secret) as mcp_client,
            ):
                answer = await mcp_client.call_tool(
                    "change",
                    {
                        "way": "query",
                        "step": "update",
                        "collection": "orders",
                        "filter": {"number": 1},
                        "update": {"$set": {"state": "paid"}},
                    },
                )
        assert answer.is_error
        assert "the right to write" in str(answer)
        assert "nothing was changed" in str(answer)
        assert "Check the arguments" not in str(answer)
        assert "not authorized" not in str(answer)
        assert await db["orders"].count_documents({"state": "paid"}) == 0
    finally:
        await client.drop_database(name)
        await client.close()


async def test_a_read_writes_no_journal_entry(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with serving(
        shop,
        config,
        MemoryAudit(),
        models=[Order],
        store=QueryStore(backing=ServiceBacking(shop)),
    ) as (
        url,
        accounts,
    ):
        editor = AccessRole(
            name="editor",
            mode=Mode.NO_DELETE,
            collections=Collections.ALL,
            rights=frozenset(
                {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT}
            ),
        )
        await accounts.create_role(editor)
        await accounts.create_user("ann", [editor.name])
        secret, _ = await accounts.create_token(
            "ann", "laptop", mode=Mode.NO_DELETE
        )
        async with connected(url, secret) as client:
            await client.call_tool(
                "query",
                {"collection": "orders", "pipeline": [{"$count": "total"}]},
            )
    assert (
        await shop[journal_collection(SERVICE_COLLECTION)].count_documents(
            {"security": False}
        )
        == 0
    )


async def test_mcp_saved_query_create_overwrite_and_delete_log_via_mcp_and_token(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with serving(
        shop,
        config,
        MemoryAudit(),
        models=[Order],
        store=QueryStore(backing=ServiceBacking(shop)),
    ) as (
        url,
        accounts,
    ):
        editor = AccessRole(
            name="editor",
            mode=Mode.NO_DELETE,
            collections=Collections.ALL,
            rights=frozenset(
                {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT}
            ),
        )
        await accounts.create_role(editor)
        await accounts.create_user("ann", [editor.name])
        secret, _ = await accounts.create_token(
            "ann", "laptop", mode=Mode.NO_DELETE
        )
        async with connected(url, secret) as client:
            created = await client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "big",
                    "collection": "orders",
                    "pipeline": [{"$limit": 5}],
                },
            )
            assert not created.is_error, created

            overwritten = await client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "big",
                    "collection": "orders",
                    "pipeline": [{"$limit": 10}],
                },
            )
            assert not overwritten.is_error, overwritten

            deleted = await client.call_tool(
                "saved",
                {"action": "delete", "name": "big"},
            )
            assert not deleted.is_error, deleted

    person = (await accounts.get_user("ann")).id
    rows = [
        r
        async for r in shop[journal_collection(SERVICE_COLLECTION)]
        .find({"security": False})
        .sort("_id", 1)
    ]
    assert [r["action"] for r in rows] == [
        "saved_save",
        "saved_save",
        "saved_delete",
    ]
    for row in rows:
        assert (row["user"], row["via"], row["token"]) == (
            person,
            "mcp",
            "laptop",
        )
        assert row["collection"] == "orders"
        assert row["status"] == "done"
        assert row["affected"] == 1
        assert secret not in str(row)

    assert rows[0]["detail"] == {
        "name": "big",
        "collection": "orders",
        "overwrite": False,
    }
    assert rows[1]["detail"] == {
        "name": "big",
        "collection": "orders",
        "overwrite": True,
    }
    assert rows[2]["detail"] == {"name": "big", "owner": person}


async def test_mcp_admin_saving_under_another_users_name_and_deleting_anothers_query(
    shop: AsyncDatabase[Any],
) -> None:
    session = Session(
        shop,
        Privileges(),
        cast(Any, MemoryAudit()),
        QueryStore(backing=ServiceBacking(shop)),
        McpConfig(mode=Mode.FULL, run=RunMode.SERVER),
        models=[Order],
    )
    assert session.accounts is not None
    await session.accounts._start()
    ann_box = session.toolbox(
        user="ann-id",
        owner="ann-id",
        owner_name="ann",
        admin=False,
        token="ann-tok",
    )
    root_box = session.toolbox(
        user="root-id",
        owner="root-id",
        owner_name="root",
        admin=True,
        token="root-tok",
    )

    saved_ann = await ann_box.call(
        "saved",
        {
            "action": "save",
            "name": "ann_report",
            "collection": "orders",
            "pipeline": [{"$limit": 3}],
        },
    )
    assert saved_ann["ok"] is True, saved_ann

    # Admin saving under ann's query name creates admin's own query (overwrite=False)
    saved_root = await root_box.call(
        "saved",
        {
            "action": "save",
            "name": "ann_report",
            "collection": "orders",
            "pipeline": [{"$limit": 7}],
        },
    )
    assert saved_root["ok"] is True, saved_root

    # Ann saves another query that only ann owns, then admin deletes it
    saved_only = await ann_box.call(
        "saved",
        {
            "action": "save",
            "name": "ann_only",
            "collection": "orders",
            "pipeline": [{"$limit": 2}],
        },
    )
    assert saved_only["ok"] is True, saved_only

    await root_box.store.refresh(0)
    deleted = await root_box.call(
        "saved", {"action": "delete", "name": "ann_only"}
    )
    assert deleted["ok"] is True, deleted

    rows = [
        r
        async for r in shop[journal_collection(SERVICE_COLLECTION)]
        .find({"security": False})
        .sort("_id", 1)
    ]
    assert [r["action"] for r in rows] == [
        "saved_save",
        "saved_save",
        "saved_save",
        "saved_delete",
    ]
    root_save = rows[1]
    assert (root_save["user"], root_save["via"], root_save["token"]) == (
        "root-id",
        "mcp",
        "root-tok",
    )
    assert root_save["detail"] == {
        "name": "ann_report",
        "collection": "orders",
        "overwrite": False,
    }

    root_delete = rows[3]
    assert (root_delete["user"], root_delete["via"], root_delete["token"]) == (
        "root-id",
        "mcp",
        "root-tok",
    )
    assert root_delete["collection"] == "orders"
    assert root_delete["status"] == "done"
    assert root_delete["affected"] == 1
    assert root_delete["detail"] == {"name": "ann_only", "owner": "ann-id"}


async def test_mcp_refused_saved_query_requests_write_no_journal_entries(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with serving(
        shop,
        config,
        MemoryAudit(),
        models=[Order],
        store=QueryStore(backing=ServiceBacking(shop)),
    ) as (
        url,
        accounts,
    ):
        editor = AccessRole(
            name="editor",
            mode=Mode.NO_DELETE,
            collections=Collections.ALL,
            rights=frozenset(
                {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT}
            ),
        )
        viewer = AccessRole(
            name="viewer_no_query",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights=frozenset({Right.READ}),
        )
        await accounts.create_role(editor)
        await accounts.create_role(viewer)
        await accounts.create_user("ann", [editor.name])
        await accounts.create_user("bob", [editor.name])
        await accounts.create_user("vic", [viewer.name])
        ann_secret, _ = await accounts.create_token(
            "ann", "ann-tok", mode=Mode.NO_DELETE
        )
        bob_secret, _ = await accounts.create_token(
            "bob", "bob-tok", mode=Mode.NO_DELETE
        )
        vic_secret, _ = await accounts.create_token(
            "vic", "vic-tok", mode=Mode.READ_ONLY
        )
        async with connected(url, ann_secret) as ann_client:
            created = await ann_client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "ann_only",
                    "collection": "orders",
                    "pipeline": [{"$limit": 3}],
                },
            )
            assert not created.is_error, created
            bad_query = await ann_client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "bad_q",
                    "collection": "orders",
                    "pipeline": [{"$out": "other"}],
                },
            )
            assert bad_query.is_error

        async with connected(url, vic_secret) as vic_client:
            no_right = await vic_client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "vic_q",
                    "collection": "orders",
                    "pipeline": [{"$limit": 1}],
                },
            )
            assert no_right.is_error

        async with connected(url, bob_secret) as bob_client:
            wrong_owner = await bob_client.call_tool(
                "saved", {"action": "delete", "name": "ann_only"}
            )
            assert wrong_owner.is_error
            assert "no saved query" in str(wrong_owner)

    rows = [
        r
        async for r in shop[journal_collection(SERVICE_COLLECTION)]
        .find({"security": False})
        .sort("_id", 1)
    ]
    assert [r["action"] for r in rows] == ["saved_save"]
    assert rows[0]["detail"]["name"] == "ann_only"


async def test_mcp_saved_query_save_overwrite_and_delete_fail_closed_when_journal_unwritable(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with serving(
        shop,
        config,
        MemoryAudit(),
        models=[Order],
        store=QueryStore(backing=ServiceBacking(shop)),
    ) as (
        url,
        accounts,
    ):
        editor = AccessRole(
            name="editor",
            mode=Mode.NO_DELETE,
            collections=Collections.ALL,
            rights=frozenset(
                {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT}
            ),
        )
        await accounts.create_role(editor)
        await accounts.create_user("ann", [editor.name])
        secret, _ = await accounts.create_token(
            "ann", "laptop", mode=Mode.NO_DELETE
        )
        async with connected(url, secret) as client:
            initial = await client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "kept",
                    "collection": "orders",
                    "pipeline": [{"$limit": 2}],
                },
            )
            assert not initial.is_error, initial

            await refuse_edit_log_writes(shop)

            # Create fails closed
            failed_create = await client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "blocked_new",
                    "collection": "orders",
                    "pipeline": [{"$limit": 4}],
                },
            )
            assert failed_create.is_error
            assert "nothing was changed" in str(failed_create).lower()
            assert (
                await shop["_beanie_admin_saved_queries"].find_one(
                    {"name": "blocked_new"}
                )
                is None
            )

            # Overwrite fails closed
            failed_overwrite = await client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "kept",
                    "collection": "orders",
                    "pipeline": [{"$limit": 99}],
                },
            )
            assert failed_overwrite.is_error
            assert "nothing was changed" in str(failed_overwrite).lower()
            kept_doc = await shop["_beanie_admin_saved_queries"].find_one(
                {"name": "kept"}
            )
            assert kept_doc is not None
            assert '"$limit": 2' in kept_doc["query_json"]

            # Delete fails closed
            failed_delete = await client.call_tool(
                "saved", {"action": "delete", "name": "kept"}
            )
            assert failed_delete.is_error
            assert "nothing was changed" in str(failed_delete).lower()
            assert (
                await shop["_beanie_admin_saved_queries"].find_one(
                    {"name": "kept"}
                )
                is not None
            )

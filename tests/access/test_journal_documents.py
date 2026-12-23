"""The journal is a Beanie Document: one collection `<service>_journal`, one
row for each entry, the indexes declared on the document. The panel, the MCP
server and the commands read and write the same one."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo import AsyncMongoClient, monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import (
    DamagedEntry,
    Journal,
    JournalEntry,
    MemoryJournal,
    journal_collection,
)
from beanie.platform.access._retain import retain
from beanie.platform.access._settings import build_journal
from beanie.platform.admin import AdminConfig
from beanie.platform.mcp import McpConfig
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

TTL = dt.timedelta(days=30)


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("journal_docs") as database:
        yield database


async def _write(journal: Journal, *, security: bool = False) -> Any:
    entry = await journal.begin(
        action="update",
        collection="orders",
        doc_ids=[1, 2],
        detail={"changes": {"state": "x"}},
        user="u1",
        security=security,
    )
    await journal.finish(entry, ok=True, affected=2)
    return entry


def test_the_collection_is_named_after_the_service_collection() -> None:
    assert journal_collection("_beanie_admin") == "_beanie_admin_journal"
    assert journal_collection("_shop") == "_shop_journal"


async def test_entries_land_in_their_own_collection_only(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _write(Journal(scratch_db, SERVICE_COLLECTION, ttl=TTL))
    names = await scratch_db.list_collection_names()
    assert "_beanie_admin_journal" in names
    assert SERVICE_COLLECTION not in names
    [row] = await scratch_db["_beanie_admin_journal"].find({}).to_list()
    assert row["security"] is False
    assert "kind" not in row
    assert row["status"] == "done"
    assert row["doc_ids"] == [1, 2]
    assert row["expires_at"] - row["at"] == TTL


async def test_a_service_name_of_its_own_names_its_own_collection(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _write(Journal(scratch_db, "_shop"))
    assert "_shop_journal" in await scratch_db.list_collection_names()
    assert (
        "_beanie_admin_journal" not in await scratch_db.list_collection_names()
    )


async def test_security_entries_are_flagged_and_never_expire(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _write(
        Journal(scratch_db, SERVICE_COLLECTION, ttl=TTL), security=True
    )
    [row] = await scratch_db["_beanie_admin_journal"].find({}).to_list()
    assert row["security"] is True
    assert row.get("expires_at") is None


async def test_the_indexes_are_the_declared_ones(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _write(Journal(scratch_db, SERVICE_COLLECTION, ttl=TTL))
    info = await scratch_db["_beanie_admin_journal"].index_information()
    assert info["journal_by_document"]["key"] == [
        ("collection", 1),
        ("doc_ids", 1),
        ("at", -1),
    ]
    assert info["journal_by_document"]["partialFilterExpression"] == {
        "security": False
    }
    assert info["journal_security_newest"]["partialFilterExpression"] == {
        "security": True
    }
    assert info["journal_expiry"]["expireAfterSeconds"] == 0
    assert info["journal_expiry"]["key"] == [("expires_at", 1)]


async def test_the_entries_read_back_as_typed_entries(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db, SERVICE_COLLECTION)
    await _write(journal)
    await _write(journal, security=True)
    [found] = await journal.entries("orders", 1)
    assert isinstance(found, JournalEntry)
    assert (found.action, found.user, found.status) == ("update", "u1", "done")
    assert found.affected == 2
    assert found.detail == {"changes": {"state": "x"}}
    [secure] = await journal.security_entries()
    assert secure.security is True


async def test_the_memory_journal_returns_the_same_entry_type() -> None:
    journal = MemoryJournal(ttl=TTL, capacity=10)
    entry = await journal.begin(
        action="update", collection="orders", doc_ids=[1], detail={}
    )
    await journal.finish(entry, ok=True, affected=1)
    [found] = await journal.entries("orders", 1)
    assert isinstance(found, JournalEntry)
    assert found.status == "done"


async def test_the_panel_the_mcp_server_and_the_commands_share_one_store(
    scratch_db: AsyncDatabase[Any],
) -> None:
    mcp = build_journal(
        scratch_db,
        McpConfig(run=RunMode.SERVER, service_collection="_shared"),
        {},
    )
    admin = build_journal(
        scratch_db,
        AdminConfig(
            run=RunMode.SERVER, secret="s" * 32, service_collection="_shared"
        ),
        {},
    )
    assert isinstance(mcp, Journal)
    assert isinstance(admin, Journal)
    await mcp.begin(action="from_mcp", collection="o", doc_ids=[7], detail={})
    await admin.begin(
        action="from_panel", collection="o", doc_ids=[7], detail={}
    )
    for reader in (mcp, admin, Journal(scratch_db, "_shared")):
        seen = {e.action for e in await reader.entries("o", 7)}
        assert seen == {"from_mcp", "from_panel"}
    assert await scratch_db["_shared_journal"].count_documents({}) == 2


async def test_retain_stamps_the_rows_of_the_journal_collection(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db, SERVICE_COLLECTION)
    await _write(journal)
    report = await retain(scratch_db, TTL, confirm=None)
    assert (report.matched, report.stamped) == (1, 1)
    rows = await scratch_db["_beanie_admin_journal"].find({}).to_list()
    stamped = [r for r in rows if r["action"] == "update"]
    assert stamped[0]["expires_at"] - stamped[0]["at"] == TTL
    assert any(r["action"] == "history_retain" and r["security"] for r in rows)
    assert SERVICE_COLLECTION not in await scratch_db.list_collection_names()


async def test_a_damaged_row_is_flagged_and_the_valid_rows_stay(
    scratch_db: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    journal = Journal(scratch_db, SERVICE_COLLECTION)
    await _write(journal)
    raw = scratch_db["_beanie_admin_journal"]
    bad = await raw.insert_many(
        [
            {
                "security": False,
                "collection": "orders",
                "doc_ids": [1],
                "action": "x",
                "status": "done",
            },
            {
                "security": False,
                "collection": "orders",
                "doc_ids": [1],
                "at": dt.datetime.now(dt.UTC),
                "action": "x",
                "stray": 1,
            },
            {
                "security": False,
                "collection": "orders",
                "doc_ids": [1],
                "at": dt.datetime.now(dt.UTC),
                "action": "x",
                "detail": None,
            },
        ]
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        found = await journal.entries("orders", 1)
    assert len(found) == 4
    flagged = [e for e in found if isinstance(e, DamagedEntry)]
    assert {e.row_id for e in flagged} == {str(i) for i in bad.inserted_ids}
    [valid] = [e for e in found if e.damaged_row() is None]
    assert valid.status == "done"
    assert len([r for r in caplog.records if "damaged" in r.message]) == 1
    assert "stray" not in caplog.text


def test_an_entry_is_frozen_and_its_words_have_limits() -> None:
    entry = JournalEntry(
        at=dt.datetime.now(dt.UTC), action="a", collection="c"
    )
    with pytest.raises(ValidationError):
        entry.action = "b"
    for field in ("action", "collection", "user", "via"):
        values: dict[str, Any] = {"action": "a", "collection": "c"}
        values[field] = "x" * 1000
        with pytest.raises(ValidationError):
            JournalEntry(at=dt.datetime.now(dt.UTC), **values)
    with pytest.raises(ValidationError):
        JournalEntry(
            at=dt.datetime.now(dt.UTC),
            action="a",
            collection="c",
            status="almost",
        )


async def test_the_retain_run_counts_what_it_stamped_in_its_own_entry(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db, SERVICE_COLLECTION)
    for _ in range(3):
        await _write(journal)
    report = await retain(scratch_db, TTL, confirm=None)
    assert report.stamped == 3
    [own] = await journal.security_entries()
    assert own.action == "history_retain"
    assert own.affected == 3
    assert own.status == "done"


class _Commands(monitoring.CommandListener):
    def __init__(self) -> None:
        self.names: list[str] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        self.names.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        """Only the names of the commands count."""

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        """Only the names of the commands count."""


async def test_the_document_is_bound_once_for_a_database() -> None:
    seen = _Commands()
    async with AsyncMongoClient(
        server_dsn(), event_listeners=[seen]
    ) as client:
        database = client[unique_database_name("journal_bind")]
        try:
            journal = Journal(database, SERVICE_COLLECTION)
            await journal.entries("orders", 1)
            seen.names.clear()
            await Journal(database, SERVICE_COLLECTION).entries("orders", 1)
            assert seen.names == ["find"]
        finally:
            await client.drop_database(database.name)

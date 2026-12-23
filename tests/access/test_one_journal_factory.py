"""One factory makes the journal for both doors. A run that may write
journals by default in the server and the embedded runs in the database; the
local run keeps its journal in memory, the same for both doors, and `history`
in the settings always wins."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import (
    Journal,
    MemoryJournal,
    journal_collection,
)
from beanie.platform.access._settings import build_journal
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._app import AdminState
from beanie.platform.mcp import McpConfig
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("one_store") as database:
        yield database


def _admin(**changes: Any) -> AdminConfig:
    return AdminConfig(**changes)


@pytest.mark.parametrize(
    "config",
    [
        McpConfig(run=RunMode.SERVER),
        _admin(run=RunMode.SERVER, secret="s" * 32),
        _admin(run=RunMode.EMBEDDED, secret="s" * 32),
    ],
)
def test_a_server_or_embedded_run_journals_in_the_database_by_default(
    scratch_db: AsyncDatabase[Any], config: Any
) -> None:
    found = build_journal(scratch_db, config, config.collections)
    assert isinstance(found, Journal)


@pytest.mark.parametrize("door", [McpConfig, AdminConfig])
@pytest.mark.parametrize("history", [None, True])
def test_the_local_run_of_both_doors_journals_in_memory(
    scratch_db: AsyncDatabase[Any], door: type[Any], history: bool | None
) -> None:
    config = door(run=RunMode.LOCAL, history=history)
    assert isinstance(build_journal(scratch_db, config, {}), MemoryJournal)


@pytest.mark.parametrize("door", [McpConfig, AdminConfig])
def test_the_local_run_keeps_no_journal_when_told_not_to(
    scratch_db: AsyncDatabase[Any], door: type[Any]
) -> None:
    config = door(run=RunMode.LOCAL, history=False)
    assert build_journal(scratch_db, config, {}) is None


def test_the_history_setting_turns_the_server_journal_off(
    scratch_db: AsyncDatabase[Any],
) -> None:
    assert (
        build_journal(
            scratch_db, McpConfig(run=RunMode.SERVER, history=False), {}
        )
        is None
    )
    assert (
        build_journal(
            scratch_db,
            AdminConfig(run=RunMode.SERVER, secret="s" * 32, history=False),
            {},
        )
        is None
    )


@pytest.mark.parametrize("door", [McpConfig, AdminConfig])
async def test_an_entry_expires_by_the_rules_of_its_collection(
    scratch_db: AsyncDatabase[Any], door: type[Any]
) -> None:
    config = (
        McpConfig(run=RunMode.SERVER, history_ttl=dt.timedelta(days=10))
        if door is McpConfig
        else AdminConfig(
            run=RunMode.SERVER,
            secret="s" * 32,
            history_ttl=dt.timedelta(days=10),
        )
    )
    journal = build_journal(
        scratch_db,
        config,
        {"orders": CollectionRules(history_ttl=dt.timedelta(days=2))},
    )
    assert journal is not None
    own = await journal.begin(
        action="update", collection="orders", doc_ids=[], detail={}
    )
    other = await journal.begin(
        action="update", collection="items", doc_ids=[], detail={}
    )
    rows = scratch_db[journal_collection(SERVICE_COLLECTION)]
    first = await rows.find_one({"_id": own})
    second = await rows.find_one({"_id": other})
    assert first is not None
    assert second is not None
    assert first["expires_at"] - first["at"] == dt.timedelta(days=2)
    assert second["expires_at"] - second["at"] == dt.timedelta(days=10)


async def test_the_local_panel_keeps_a_journal_unless_told_not_to(
    scratch_db: AsyncDatabase[Any],
) -> None:
    on = AdminState(AdminConfig(), database=scratch_db)
    off = AdminState(AdminConfig(history=False), database=scratch_db)
    assert await on.ensure() is not None
    assert await off.ensure() is not None
    assert on.journal is not None
    assert off.journal is None


async def test_the_local_journal_follows_the_rules_of_its_collections(
    scratch_db: AsyncDatabase[Any],
) -> None:
    config = McpConfig(run=RunMode.LOCAL, history_ttl=dt.timedelta(days=10))
    journal = build_journal(
        scratch_db,
        config,
        {"orders": CollectionRules(history_ttl=dt.timedelta(days=2))},
    )
    assert journal is not None
    await journal.begin(
        action="update", collection="orders", doc_ids=[1], detail={}
    )
    assert await scratch_db.list_collection_names() == []


@pytest.mark.parametrize("door", [McpConfig, AdminConfig])
async def test_the_local_journal_respects_history_memory_entries_on_both_doors(
    scratch_db: AsyncDatabase[Any], door: type[Any]
) -> None:
    assert door().history_memory_entries == 10_000
    for bad in (0, -5):
        with pytest.raises(
            ValidationError,
            match=r"history_memory_entries[\s\S]*greater than or equal to 1",
        ):
            door(history_memory_entries=bad)

    config = door(run=RunMode.LOCAL, history_memory_entries=3)
    journal = build_journal(scratch_db, config, {})
    assert isinstance(journal, MemoryJournal)
    for number in range(5):
        entry = await journal.begin(
            action="update", collection="orders", doc_ids=[number], detail={}
        )
        await journal.finish(entry, ok=True, affected=1)
    assert await journal.entries("orders", 0) == []
    assert await journal.entries("orders", 1) == []
    assert [i for i in range(5) if await journal.entries("orders", i)] == [
        2,
        3,
        4,
    ]

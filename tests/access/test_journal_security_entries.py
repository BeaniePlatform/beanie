"""Security entries of the journal can be read back, newest first, and never expire."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import JournalError
from beanie.platform.access._journal import Journal, journal_collection
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

STORE = "_beanie_admin"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_security_entries") as db:
        yield db


async def _security(journal: Journal, action: str, user: str = "root") -> None:
    entry = await journal.begin(
        action=action,
        collection="",
        doc_ids=[],
        detail={"who": "x"},
        user=user,
        security=True,
    )
    await journal.finish(entry, ok=True, affected=1)


async def test_the_entries_come_newest_first_and_leave_data_entries_out(
    shop: AsyncDatabase[Any],
) -> None:
    journal = Journal(shop, STORE, ttl=dt.timedelta(days=1))
    await _security(journal, "approve_account")
    await journal.begin(
        action="update",
        collection="orders",
        doc_ids=[1],
        detail={},
        user="ann",
    )
    await _security(journal, "reject_account")
    found = await journal.security_entries()
    assert [entry.action for entry in found] == [
        "reject_account",
        "approve_account",
    ]
    assert all(entry.security for entry in found)


async def test_an_entry_older_than_the_journal_span_is_still_there(
    shop: AsyncDatabase[Any],
) -> None:
    journal = Journal(shop, STORE, ttl=dt.timedelta(days=1))
    await _security(journal, "approve_account")
    await shop[journal_collection(STORE)].update_many(
        {"security": True},
        {"$set": {"at": dt.datetime.now(dt.UTC) - dt.timedelta(days=900)}},
    )
    found = await journal.security_entries()
    assert [entry.action for entry in found] == ["approve_account"]
    assert found[0].expires_at is None


async def test_the_limit_keeps_the_newest_entries(
    shop: AsyncDatabase[Any],
) -> None:
    journal = Journal(shop, STORE)
    for number in range(5):
        await _security(journal, f"a{number}")
    found = await journal.security_entries(limit=2)
    assert [entry.action for entry in found] == ["a4", "a3"]


async def test_a_database_that_cannot_be_read_is_an_error_with_a_hint() -> (
    None
):
    name = unique_database_name("acc_security_entries_down")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        async with failpoint(
            client, data={"failCommands": ["find"], "errorCode": 13}
        ):
            with pytest.raises(JournalError) as raised:
                await Journal(client[name], STORE).security_entries()
        assert raised.value.beanie_hint


async def test_the_newest_security_entries_are_found_by_an_index(
    shop: AsyncDatabase[Any],
) -> None:
    journal = Journal(shop, STORE)
    await _security(journal, "approve_account")
    plan = await (
        shop[journal_collection(STORE)]
        .find({"security": True})
        .sort([("at", -1), ("_id", -1)])
        .explain()
    )
    assert "journal_security_newest" in json.dumps(plan, default=str)
    assert "COLLSCAN" not in json.dumps(plan, default=str)

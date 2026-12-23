"""What the journal says when things go wrong: a call that is stopped in the
middle of a write closes its entry as interrupted, a closing that fails is
logged, and a history that cannot be read is an error, not an empty list.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import JournalError
from beanie.platform.access._audited import audited
from beanie.platform.access._journal import Actor, Journal, journal_collection
from beanie.platform.access._trail import Trail
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

STORE = "_beanie_admin"


def _trail(journal: Journal) -> Trail:
    return Trail(
        journal=journal,
        audit=None,
        user="ann",
        actor=Actor(),
        max_time_ms=1000,
    )


async def test_a_call_stopped_in_the_middle_of_a_write_is_interrupted() -> (
    None
):
    async with scratch_database("acc_jf_cancel") as db:
        started = asyncio.Event()

        async def write() -> int:
            started.set()
            await asyncio.sleep(60)
            return 1

        call = asyncio.create_task(
            _trail(Journal(db)).journaled(
                "update",
                "orders",
                ["a"],
                {},
                write,
                lambda outcome: (outcome, None),
            )
        )
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        row = await db[journal_collection(STORE)].find_one({"security": False})
        assert row is not None
        assert row["status"] == "interrupted"
        assert row["closed"] is not None


async def test_an_entry_that_cannot_be_closed_is_logged_with_its_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("acc_jf_close") as db:
        journal = Journal(db)
        entry = await journal.begin(
            action="update", collection="orders", doc_ids=["a"], detail={}
        )
        await db.command(
            "collMod",
            journal_collection(STORE),
            validator={"status": {"$ne": "done"}},
        )
        with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
            await journal.finish(entry, ok=True, affected=1)
        row = await db[journal_collection(STORE)].find_one({"_id": entry})
        assert row is not None
        assert row["status"] == "pending"
        assert str(entry) in caplog.text
        assert "could not be closed" in caplog.text


async def _unreadable(db: AsyncDatabase[Any]) -> None:
    """The service collection as a view that fails when it is read."""
    await db["orders"].insert_one({"n": 1})
    await db.create_collection(
        journal_collection(STORE),
        viewOn="orders",
        pipeline=[{"$match": {"$expr": {"$divide": [1, 0]}}}],
    )


async def test_a_history_that_cannot_be_read_is_an_error_with_a_hint() -> None:
    async with scratch_database("acc_jf_read") as db:
        await _unreadable(db)
        with pytest.raises(JournalError) as caught:
            await Journal(db).entries("orders", "a")
        assert caught.value.beanie_hint is not None
        assert STORE in caught.value.beanie_hint
        assert "divide" not in str(caught.value)


@pytest.mark.parametrize("security", [False, True])
async def test_an_audited_call_that_is_stopped_is_interrupted(
    security: bool,
) -> None:
    async with scratch_database("acc_jf_audited") as db:
        started = asyncio.Event()

        async def write() -> int:
            started.set()
            await asyncio.sleep(60)
            return 1

        call = asyncio.create_task(
            audited(
                Journal(db),
                user="ann",
                action="role_add",
                collection="",
                doc_ids=[],
                detail={},
                write=write,
                affected=lambda _: 0,
                security=security,
            )
        )
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        row = await db[journal_collection(STORE)].find_one(
            {"action": "role_add"}
        )
        assert row is not None
        assert row["status"] == "interrupted"
        assert row["closed"] is not None

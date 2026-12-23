"""The entries about people, rights and the history itself are kept for good:
they get no expiry, and `history retain` never changes them, not even the
entries of its own earlier runs.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie.platform.access._account_log import log_change
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._retain import retain
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

STORE = "_beanie_admin"
MONTH = dt.timedelta(days=30)


async def _done() -> None:
    await asyncio.sleep(0)


async def test_an_entry_about_rights_has_no_expiry_beside_one_about_data() -> (
    None
):
    async with scratch_database("acc_sec_ttl") as db:
        journal = Journal(db, ttl=MONTH)
        data = await journal.begin(
            action="update", collection="orders", doc_ids=["a"], detail={}
        )
        rights = await journal.begin(
            action="role_add",
            collection="",
            doc_ids=[],
            detail={},
            security=True,
        )
        kept = await db[journal_collection(STORE)].find_one({"_id": rights})
        gone = await db[journal_collection(STORE)].find_one({"_id": data})
        assert kept is not None
        assert gone is not None
        assert kept.get("expires_at") is None
        assert kept["security"] is True
        assert gone.get("expires_at") is not None
        assert gone["security"] is False


async def test_a_change_of_people_is_written_as_a_kept_entry() -> None:
    async with scratch_database("acc_sec_change") as db:
        journal = Journal(db, ttl=MONTH)
        await log_change(
            journal,
            user="boss",
            action="user_add",
            detail={"name": "ann"},
            change=_done,
        )
        row = await db[journal_collection(STORE)].find_one(
            {"action": "user_add"}
        )
        assert row is not None
        assert row["security"] is True
        assert row["status"] == "done"
        assert row.get("expires_at") is None


async def test_retain_leaves_the_kept_entries_and_its_own_past_runs() -> None:
    async with scratch_database("acc_sec_retain") as db:
        journal = Journal(db)
        old = dt.datetime.now(dt.UTC) - dt.timedelta(days=400)
        await journal.begin(
            action="update", collection="orders", doc_ids=["a"], detail={}
        )
        kept = await journal.begin(
            action="approve_account",
            collection="",
            doc_ids=[],
            detail={},
            security=True,
        )
        await db[journal_collection(STORE)].update_many(
            {}, {"$set": {"at": old}}
        )
        long = dt.timedelta(days=500)
        dry = await retain(db, long, dry_run=True)
        assert (dry.matched, dry.stamped) == (1, 1)
        await retain(db, long)
        again = await retain(db, long, dry_run=True)
        assert (again.matched, again.stamped) == (1, 0)
        row = await db[journal_collection(STORE)].find_one({"_id": kept})
        assert row is not None
        assert row.get("expires_at") is None
        runs = await db[journal_collection(STORE)].count_documents(
            {"action": "history_retain"}
        )
        assert runs == 1
        assert (
            await db[journal_collection(STORE)].count_documents(
                {"action": "history_retain", "expires_at": {"$ne": None}}
            )
            == 0
        )


async def test_the_error_of_a_failed_run_is_the_safe_database_text() -> None:
    name = unique_database_name("acc_sec_err")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await Journal(db).begin(
                action="update", collection="a", doc_ids=[], detail={}
            )
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["update"], "errorCode": 2},
            ):
                with pytest.raises(OperationFailure):
                    await retain(db, MONTH)
            row = await db[journal_collection(STORE)].find_one(
                {"action": "history_retain"}
            )
            assert row is not None
            assert row["status"] == "failed"
            assert row["error"].startswith("the database refused the request")
            assert "failCommand" not in row["error"]
        finally:
            await client.drop_database(name)


async def test_a_run_that_is_stopped_closes_its_entry_with_the_kind_of_stop() -> (
    None
):
    name = unique_database_name("acc_sec_stop")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await Journal(db).begin(
                action="update", collection="a", doc_ids=[], detail={}
            )
            async with failpoint(
                client,
                mode={"times": 1},
                data={
                    "failCommands": ["update"],
                    "blockConnection": True,
                    "blockTimeMS": 2000,
                },
            ):
                run = asyncio.create_task(retain(db, MONTH))
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    if await db[journal_collection(STORE)].count_documents(
                        {"action": "history_retain"}
                    ):
                        break
                await asyncio.sleep(0.5)
                run.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await run
            row = await db[journal_collection(STORE)].find_one(
                {"action": "history_retain"}
            )
            assert row is not None
            assert row["status"] == "failed"
            assert row["error"] == "CancelledError"
        finally:
            await client.drop_database(name)

"""Journal TTL parsing, per-collection overrides, expiry index, and real server expiry.

`history_ttl` accepts days (`365d`), weeks (`12w`), or `off` (keep forever).
Each entry records `expires_at` and the first write creates a partial TTL index
on `_beanie_admin`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie.exceptions import AccessError
from beanie.platform.access import Keep
from beanie.platform.access._journal import (
    DEFAULT_TTL,
    Journal,
    journal_collection,
    parse_toml_ttl,
)
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

STORE = "_beanie_admin"


@pytest.mark.parametrize(
    "text, days",
    [("P365D", 365), ("P12W", 84), ("P1D", 1), ("P90D", 90)],
)
def test_a_ttl_is_iso_duration(text: str, days: int) -> None:
    assert parse_toml_ttl(text) == dt.timedelta(days=days)


def test_forever_keeps_for_ever() -> None:
    assert parse_toml_ttl("forever") is Keep.FOREVER


@pytest.mark.parametrize(
    "text", ["abc", "P0D", "-P5D", "", "10", "1y", "off", "12w"]
)
def test_a_value_that_is_not_a_ttl_is_refused_with_a_hint(text: str) -> None:
    with pytest.raises(AccessError, match="history_ttl") as found:
        parse_toml_ttl(text)
    assert found.value.beanie_hint is not None
    assert "P365D" in found.value.beanie_hint


def test_the_default_is_a_year() -> None:
    assert dt.timedelta(days=365) == DEFAULT_TTL


async def test_an_entry_expires_at_its_time_plus_the_ttl() -> None:
    async with scratch_database("acc_ttl_exp") as db:
        journal = Journal(db, ttl=dt.timedelta(days=10))
        entry = await journal.begin(
            action="update", collection="orders", doc_ids=[], detail={}
        )
        row = await db[journal_collection(STORE)].find_one({"_id": entry})
        assert row is not None
        assert row["expires_at"] - row["at"] == dt.timedelta(days=10)


async def test_off_writes_no_expiry() -> None:
    async with scratch_database("acc_ttl_off") as db:
        journal = Journal(db, ttl=None)
        entry = await journal.begin(
            action="update", collection="orders", doc_ids=[], detail={}
        )
        row = await db[journal_collection(STORE)].find_one({"_id": entry})
        assert row is not None
        assert row.get("expires_at") is None


async def test_the_ttl_of_a_collection_beats_the_global_one() -> None:
    async with scratch_database("acc_ttl_own") as db:
        journal = Journal(
            db,
            ttl=dt.timedelta(days=10),
            ttl_of=lambda collection: (
                dt.timedelta(days=3650) if collection == "payments" else None
            ),
        )
        one = await journal.begin(
            action="update", collection="payments", doc_ids=[], detail={}
        )
        two = await journal.begin(
            action="update", collection="orders", doc_ids=[], detail={}
        )
        pay = await db[journal_collection(STORE)].find_one({"_id": one})
        order = await db[journal_collection(STORE)].find_one({"_id": two})
        assert pay is not None
        assert order is not None
        assert pay["expires_at"] - pay["at"] == dt.timedelta(days=3650)
        assert order["expires_at"] - order["at"] == dt.timedelta(days=10)


async def test_a_model_may_keep_for_ever_while_the_rest_expires() -> None:
    async with scratch_database("acc_ttl_ever") as db:
        journal = Journal(
            db,
            ttl=dt.timedelta(days=10),
            ttl_of=lambda collection: (
                Keep.FOREVER if collection == "ledger" else None
            ),
        )
        one = await journal.begin(
            action="update", collection="ledger", doc_ids=[], detail={}
        )
        row = await db[journal_collection(STORE)].find_one({"_id": one})
        assert row is not None
        assert row.get("expires_at") is None


async def test_the_expiry_index_is_made_by_the_first_entry_and_is_partial() -> (
    None
):
    async with scratch_database("acc_ttl_idx") as db:
        journal = Journal(db, ttl=dt.timedelta(days=1))
        assert (
            journal_collection(STORE) not in await db.list_collection_names()
        )
        await journal.begin(
            action="update", collection="orders", doc_ids=[], detail={}
        )
        info = await db[journal_collection(STORE)].index_information()
        assert "journal_by_document" in info
        index = info["journal_expiry"]
        assert index["key"] == [("expires_at", 1)]
        assert index["expireAfterSeconds"] == 0
        assert index["partialFilterExpression"] == {"security": False}


async def test_without_the_right_to_make_the_index_the_entry_is_still_written(
    caplog: pytest.LogCaptureFixture,
) -> None:
    name = unique_database_name("acc_ttl_nidx")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            journal = Journal(db, ttl=dt.timedelta(days=1))
            async with failpoint(
                client,
                mode={"skip": 1},
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with caplog.at_level(
                    logging.WARNING, logger="beanie.platform.access"
                ):
                    await journal.begin(
                        action="update",
                        collection="orders",
                        doc_ids=[],
                        detail={},
                    )
                    await journal.begin(
                        action="update",
                        collection="orders",
                        doc_ids=[],
                        detail={},
                    )
            assert (
                await db[journal_collection(STORE)].count_documents(
                    {"security": False}
                )
                == 2
            )
            warnings = [
                record
                for record in caplog.records
                if "expire" in record.getMessage()
            ]
            assert len(warnings) == 1
        finally:
            await client.drop_database(name)


async def test_a_real_expiry_removes_old_entries_and_keeps_the_rest(
    cli: AsyncMongoClient[Any],
) -> None:
    try:
        await cli.admin.command("setParameter", 1, ttlMonitorSleepSecs=1)
    except OperationFailure:
        pytest.skip("the test server does not allow setParameter")
    async with scratch_database("acc_ttl_real") as db:
        journal = Journal(db, ttl=dt.timedelta(days=1))
        await journal.begin(
            action="keep", collection="orders", doc_ids=[], detail={}
        )
        now = dt.datetime.now(dt.UTC)
        await db[journal_collection(STORE)].insert_many(
            [
                {
                    "security": False,
                    "action": "old",
                    "expires_at": now - dt.timedelta(minutes=5),
                },
                {"security": False, "action": "no-expiry"},
            ]
        )
        left: set[str] = set()
        for _ in range(40):
            await asyncio.sleep(0.5)
            left = {
                row["action"]
                async for row in db[journal_collection(STORE)].find(
                    {"security": False}
                )
            }
            if "old" not in left:
                break
        assert "old" not in left
        assert {"keep", "no-expiry"} <= left


async def test_an_expiry_index_that_failed_is_made_by_a_later_entry() -> None:
    name = unique_database_name("acc_jt_retry")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            journal = Journal(db, ttl=dt.timedelta(days=30))
            async with failpoint(
                client,
                mode={"skip": 1},
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                await journal.begin(
                    action="a", collection="c", doc_ids=[], detail={}
                )
            assert (
                "journal_expiry"
                not in await db[journal_collection(STORE)].index_information()
            )
            await journal.begin(
                action="b", collection="c", doc_ids=[], detail={}
            )
            assert (
                "journal_expiry"
                in await db[journal_collection(STORE)].index_information()
            )
        finally:
            await client.drop_database(name)


async def test_an_expiry_index_that_exists_is_not_made_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    name = unique_database_name("acc_jt_once")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            journal = Journal(db, ttl=dt.timedelta(days=30))
            await journal.begin(
                action="a", collection="c", doc_ids=[], detail={}
            )
            async with failpoint(
                client,
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with caplog.at_level(
                    logging.WARNING, logger="beanie.platform.access"
                ):
                    await journal.begin(
                        action="b", collection="c", doc_ids=[], detail={}
                    )
            assert caplog.text == ""
            assert (
                await db[journal_collection(STORE)].count_documents(
                    {"security": False}
                )
                == 2
            )
        finally:
            await client.drop_database(name)

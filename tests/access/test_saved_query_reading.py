"""Reading the saved queries never writes and never stops for one bad
document: a document that is not a saved query of this format is skipped and
named in the log by its id only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import MalformedQueryError
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

STORE = "_beanie_admin_saved_queries"
SIMPLE: dict[str, Any] = {"collection": "orders", "pipeline": []}
GOOD = {
    "_id": "saved:u1:good",
    "name": "good",
    "query_json": '{"collection": "orders", "pipeline": []}',
    "owner_id": "u1",
    "owner_name": "ann",
}
# written by a version that kept the NAME of the owner
NAMED_OWNER = {
    "_id": "saved:big",
    "name": "big",
    "query_json": '{"collection": "orders", "pipeline": []}',
    "owner": "ann",
}
SECRET = "private-filter-value"


async def _people() -> dict[str, str]:
    await asyncio.sleep(0)
    return {"u1": "ann"}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_sqr") as db:
        yield db


async def test_reading_leaves_a_document_with_a_name_as_owner_alone(
    shop: AsyncDatabase[Any],
) -> None:
    await shop[STORE].insert_many([dict(GOOD), dict(NAMED_OWNER)])
    store = QueryStore(backing=ServiceBacking(shop, directory=_people))
    await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["good"]
    assert store.names(user="ann", on=ALL_COLLECTIONS) == []
    assert store.last_error is None
    assert await shop[STORE].find_one({"_id": "saved:big"}) == NAMED_OWNER
    assert await shop[STORE].count_documents({}) == 2


async def test_a_database_that_refuses_writes_still_shows_the_queries() -> (
    None
):
    name = unique_database_name("acc_sqr_ro")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await db[STORE].insert_many([dict(GOOD), dict(NAMED_OWNER)])
            async with failpoint(
                client,
                data={
                    "failCommands": ["update", "delete", "insert"],
                    "errorCode": 13,
                },
            ):
                store = QueryStore(
                    backing=ServiceBacking(db, directory=_people)
                )
                await store.refresh(max_age=0)
            assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["good"]
            assert store.last_error is None
        finally:
            await client.drop_database(name)


async def test_a_document_that_is_not_a_query_is_named_by_id_in_the_log(
    shop: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    await shop[STORE].insert_many(
        [
            dict(GOOD),
            {
                "_id": "saved:noname",
                "owner_id": "u1",
                "query_json": f'{{"filter": "{SECRET}"}}',
            },
            {**NAMED_OWNER, "query_json": f'{{"filter": "{SECRET}"}}'},
        ]
    )
    store = QueryStore(backing=ServiceBacking(shop, directory=_people))
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["good"]
    assert "saved:noname" in caplog.text
    assert "saved:big" in caplog.text
    assert SECRET not in caplog.text


async def test_two_deletes_of_one_query_leave_one_clean_refusal(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore(backing=ServiceBacking(shop))
    await store.asave("mine", SIMPLE, user="u1", on=ALL_COLLECTIONS)
    results = await asyncio.gather(
        store.adelete("mine", user="u1", on=ALL_COLLECTIONS),
        store.adelete("mine", user="u1", on=ALL_COLLECTIONS),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, BaseException)]
    assert len(refused) == 1
    assert isinstance(refused[0], MalformedQueryError)

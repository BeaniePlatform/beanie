"""Saved queries are a Beanie Document: one collection
`<service>_saved_queries`, one row for each query and owner, no `kind` field,
and a row that is not a query of this format is skipped and named in the log."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie.exceptions import AccessError
from beanie.platform.access._saved_queries import (
    SavedQuery,
    ServiceBacking,
    saved_queries_collection,
)
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

QUERY = '{"collection": "orders", "pipeline": []}'
ITEM: dict[str, Any] = {
    "query": {"collection": "orders", "pipeline": []},
    "description": None,
    "owner": "ann",
    "owner_name": "ann",
}


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("sq_docs") as database:
        yield database


def test_the_collection_is_named_after_the_service_collection() -> None:
    assert (
        saved_queries_collection("_beanie_admin")
        == "_beanie_admin_saved_queries"
    )
    assert saved_queries_collection("_shop") == "_shop_saved_queries"


async def test_a_query_lands_in_its_own_collection_only(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await ServiceBacking(scratch_db, "_shop").save("big", ITEM)
    names = await scratch_db.list_collection_names()
    assert names == ["_shop_saved_queries"]
    [row] = await scratch_db["_shop_saved_queries"].find({}).to_list()
    assert row["name"] == "big"
    assert "kind" not in row
    assert row["owner_id"] == "ann"
    assert row["changed"] >= row["created"]


async def test_a_row_over_a_limit_is_skipped_and_named_in_the_log(
    scratch_db: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    backing = ServiceBacking(scratch_db, "_shop")
    await backing.save("big", ITEM)
    base = {"query_json": QUERY, "owner_id": "ann"}
    await scratch_db["_shop_saved_queries"].insert_many(
        [
            {"_id": "saved:long", "name": "n" * 65, **base},
            {
                "_id": "saved:note",
                "name": "note",
                "description": "d" * 1001,
                **base,
            },
            {"_id": "saved:extra", "name": "extra", "stray": 1, **base},
        ]
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        rows = await backing.load()
    assert [r["name"] for r in rows] == ["big"]
    for ref in ("saved:long", "saved:note", "saved:extra"):
        assert ref in caplog.text


async def test_a_person_cannot_have_two_rows_of_one_name(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await ServiceBacking(scratch_db, "_shop").save("big", ITEM)
    with pytest.raises(DuplicateKeyError):
        await scratch_db["_shop_saved_queries"].insert_one(
            {"name": "big", "query_json": QUERY, "owner_id": "ann"}
        )


def test_a_saved_query_cannot_be_changed_after_it_is_read() -> None:
    row = SavedQuery(name="big", query_json=QUERY, owner_id="ann")
    with pytest.raises(ValidationError):
        row.name = "other"


async def test_many_saves_of_one_name_at_once_leave_one_row(
    scratch_db: AsyncDatabase[Any],
) -> None:
    backing = ServiceBacking(scratch_db, "_shop")
    for round_ in range(3):
        name = f"big{round_}"
        refs = await asyncio.gather(
            *(
                backing.save(name, {**ITEM, "description": str(n)})
                for n in range(16)
            )
        )
        assert len(set(refs)) == 1
        assert (
            await scratch_db["_shop_saved_queries"].count_documents(
                {"name": name}
            )
            == 1
        )


async def test_a_database_user_who_may_not_make_the_index_is_told_how() -> (
    None
):
    name = unique_database_name("sq_index")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        try:
            async with failpoint(
                client,
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with pytest.raises(AccessError) as refused:
                    await ServiceBacking(client[name], "_shop").save(
                        "big", ITEM
                    )
            assert refused.value.args[0].startswith(
                "the saved queries could not make its index"
            )
            assert "_shop_saved_queries" in str(refused.value.beanie_hint)
            assert isinstance(refused.value.__cause__, PyMongoError)
        finally:
            await client.drop_database(name)


async def test_a_delete_of_an_id_that_is_none_is_no_error(
    scratch_db: AsyncDatabase[Any],
) -> None:
    backing = ServiceBacking(scratch_db, "_shop")
    ref = await backing.save("big", ITEM)
    await backing.delete("not an id")
    await backing.delete(ref)
    assert await scratch_db["_shop_saved_queries"].count_documents({}) == 0
    again = await backing.save("big", ITEM)
    assert again != ref

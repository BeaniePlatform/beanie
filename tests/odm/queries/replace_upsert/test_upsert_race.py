"""`upsert(on_insert=...)` is an update, then an insert if nothing matched. When
another call inserts the document in between, the insert hits the unique
index and the upsert runs its update again instead of failing
(docs/odm/update.md, "Limits of upsert")."""

import asyncio
from typing import Annotated

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import Insert, before_event
from beanie.bulk import WriterResult
from beanie.fields import Indexed
from beanie.operators import Inc
from tests.support.database import init

pytestmark = pytest.mark.feature


class Stock(Document):
    sku: Annotated[str, Indexed(unique=True)]
    qty: int = 0


class Racing(Document):
    sku: Annotated[str, Indexed(unique=True)]
    qty: int = 0
    # a hook runs a competing write exactly once, between update and insert
    rival: bool = False

    @before_event(Insert)
    async def let_a_rival_in_first(self):
        if self.rival:
            await Racing.get_pymongo_collection().insert_one(
                {"sku": self.sku, "qty": 10, "rival": False}
            )


class TwoKeys(Document):
    name: str
    code: Annotated[str, Indexed(unique=True)]


@pytest.fixture
async def database():
    async with init(Stock, Racing, TwoKeys) as database:
        yield database


async def test_a_rival_insert_in_between_does_not_fail_the_upsert(database):
    result = await Racing.find_one(Racing.sku == "a").upsert(
        Inc({Racing.qty: 1}),
        on_insert=Racing(sku="a", qty=1, rival=True),
    )
    assert isinstance(result, WriterResult)
    assert result.matched_count == 1
    assert result.modified_count == 1
    assert result.upserted_id is None
    stored = await Racing.find(Racing.sku == "a").to_list()
    assert len(stored) == 1
    # the rival's document got the update: 10 + 1
    assert stored[0].qty == 11


async def test_the_same_for_update_many(database):
    result = await Racing.find(Racing.sku == "b").upsert(
        Inc({Racing.qty: 1}),
        on_insert=Racing(sku="b", qty=1, rival=True),
    )
    assert isinstance(result, WriterResult)
    assert result.matched_count == 1
    assert result.modified_count == 1
    assert result.upserted_id is None
    stored = await Racing.find(Racing.sku == "b").to_list()
    assert len(stored) == 1
    assert stored[0].qty == 11


async def test_many_parallel_upserts_make_one_document_and_count_all(database):
    async def one():
        await Stock.find_one(Stock.sku == "x").upsert(
            Inc({Stock.qty: 1}), on_insert=Stock(sku="x", qty=1)
        )

    await asyncio.gather(*[one() for _ in range(20)])
    stored = await Stock.find(Stock.sku == "x").to_list()
    assert len(stored) == 1
    assert stored[0].qty == 20


async def test_a_duplicate_on_another_unique_field_is_still_an_error(database):
    await TwoKeys(name="first", code="c1").insert()
    with pytest.raises(DuplicateKeyError):
        await TwoKeys.find_one(TwoKeys.name == "second").upsert(
            {"$set": {"name": "second"}},
            on_insert=TwoKeys(name="second", code="c1"),
        )
    assert await TwoKeys.count() == 1


async def test_an_upsert_without_a_race_still_inserts_and_updates(database):
    first_doc = Stock(sku="y", qty=1)
    first_result = await Stock.find_one(Stock.sku == "y").upsert(
        Inc({Stock.qty: 1}), on_insert=first_doc
    )
    assert isinstance(first_result, WriterResult)
    assert first_result.upserted_id == first_doc.id
    second_result = await Stock.find_one(Stock.sku == "y").upsert(
        Inc({Stock.qty: 1}), on_insert=Stock(sku="y", qty=1)
    )
    assert isinstance(second_result, WriterResult)
    assert second_result.matched_count == 1
    assert second_result.upserted_id is None
    stored = await Stock.find_one(Stock.sku == "y")
    assert stored.qty == 2

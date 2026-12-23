"""`ignore_cache=True` reads the database for one call and neither takes the
stored result nor changes it (docs odm/cache.md "Skip the cache")."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str
    n: int

    class Settings:
        use_cache = True


PIPELINE = [{"$match": {"n": {"$gt": 0}}}, {"$sort": {"n": 1}}]


@pytest.fixture
async def items():
    async with init(Item):
        await Item.insert_many(
            [Item(name=c, n=i) for i, c in enumerate("abc", 1)]
        )
        yield


async def bump() -> None:
    await Item.get_pymongo_collection().update_many({}, {"$inc": {"n": 10}})


async def test_find_with_ignore_cache_reads_the_database(items):
    await Item.find(Item.n >= 1).sort("name").to_list()
    await bump()

    cached = await Item.find(Item.n >= 1).sort("name").to_list()
    fresh = (
        await Item.find(Item.n >= 1, ignore_cache=True).sort("name").to_list()
    )

    assert [item.n for item in cached] == [1, 2, 3]
    assert [item.n for item in fresh] == [11, 12, 13]


async def test_aggregate_with_ignore_cache_reads_the_database(items):
    await Item.aggregate(PIPELINE).to_list()
    await bump()

    cached = await Item.aggregate(PIPELINE).to_list()
    fresh = await Item.aggregate(PIPELINE, ignore_cache=True).to_list()

    assert [row["n"] for row in cached] == [1, 2, 3]
    assert [row["n"] for row in fresh] == [11, 12, 13]


async def test_a_read_with_ignore_cache_does_not_change_the_stored_result(
    items,
):
    await Item.find(Item.n >= 1).sort("name").to_list()
    await bump()

    await Item.find(Item.n >= 1, ignore_cache=True).to_list()
    after = await Item.find(Item.n >= 1).sort("name").to_list()

    assert [item.n for item in after] == [1, 2, 3]

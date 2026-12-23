"""The calls that use the query cache (docs odm/cache.md "How it works"): for
each of them the second run returns the stored answer although the data
changed behind Beanie's back."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.contract


class Owner(Document):
    name: str


class Item(Document):
    name: str
    n: int
    owner: Link[Owner] | None = None

    class Settings:
        use_cache = True


PIPELINE = [{"$group": {"_id": None, "total": {"$sum": "$n"}}}]

Call = Callable[[], Awaitable[Any]]

CALLS: dict[str, Call] = {
    "find": lambda: Item.find(Item.n < 5).to_list(),
    "find with fetch_links": lambda: Item.find(
        Item.n < 5, fetch_links=True
    ).to_list(),
    "find_one": lambda: Item.find_one(Item.n == 3),
    "find_one with fetch_links": lambda: Item.find_one(
        Item.n == 3, fetch_links=True
    ),
    "aggregate": lambda: Item.aggregate(PIPELINE).to_list(),
    "sum": lambda: Item.sum(Item.n),
    "avg": lambda: Item.avg(Item.n),
    "min": lambda: Item.min(Item.n),
    "max": lambda: Item.max(Item.n),
}


@pytest.fixture
async def items():
    async with init(Owner, Item):
        owner = await Owner(name="o").insert()
        await Item.insert_many(
            [Item(name=f"i{i}", n=i, owner=owner) for i in range(10)]
        )
        yield


@pytest.mark.parametrize("name", list(CALLS))
async def test_the_second_run_returns_the_stored_answer(items, name):
    call = CALLS[name]
    first = await call()

    await Item.get_pymongo_collection().update_many({}, {"$inc": {"n": 100}})
    changed = await Item.get_pymongo_collection().find_one({"name": "i3"})
    assert changed is not None
    assert changed["n"] == 103

    assert await call() == first


async def test_the_answer_of_an_aggregation_does_not_change_on_a_hit(items):
    first = await Item.aggregate(PIPELINE).to_list()
    second = await Item.aggregate(PIPELINE).to_list()

    assert first == second == [{"_id": None, "total": 45}]


async def test_a_find_one_with_links_reads_the_database_when_told_to(items):
    await Item.find_one(Item.n == 3, fetch_links=True)
    await Owner.get_pymongo_collection().update_many(
        {}, {"$set": {"name": "changed"}}
    )

    cached = await Item.find_one(Item.n == 3, fetch_links=True)
    fresh = await Item.find_one(
        Item.n == 3, fetch_links=True, ignore_cache=True
    )

    assert isinstance(cached.owner, Owner)
    assert cached.owner.name == "o"
    assert fresh.owner.name == "changed"

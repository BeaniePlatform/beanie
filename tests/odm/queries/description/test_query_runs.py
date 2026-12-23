"""A query holds no cursor and keeps no state of a run: every `async for`,
`to_list()` and `count()` starts a new read, and a run leaves the query as it
was (docs/odm/find.md, "The query is a description")."""

from collections.abc import Callable
from typing import Any

import pytest

from beanie import Document
from beanie.fields import Link
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature

ROWS = 8


class Item(Document):
    rank: int
    tag: str = "a"


class CachedItem(Document):
    rank: int

    class Settings:
        use_cache = True


class Owner(Document):
    name: str = ""


class Pet(Document):
    name: str = ""
    owner: Link[Owner] | None = None


@pytest.fixture
async def database():
    async with init(Item, CachedItem, Owner, Pet) as database:
        await Item.insert_many([Item(rank=i) for i in range(ROWS)])
        await CachedItem.insert_many([CachedItem(rank=i) for i in range(ROWS)])
        yield database


def snapshot(query: Any) -> dict[str, Any]:
    """What a query holds, copied one level deep, to show a change in place."""
    return {
        name: dict(value) if isinstance(value, dict) else value
        for name, value in vars(query).items()
    }


READS: dict[str, Callable[[Any], Any]] = {
    "to_list": lambda q: q.to_list(),
    "count": lambda q: q.count(),
    "exists": lambda q: q.exists(),
    "first_or_none": lambda q: q.first_or_none(),
    "distinct": lambda q: q.distinct("tag"),
}


@pytest.mark.parametrize(
    "name", ["count", "exists", "first_or_none", "distinct"]
)
@pytest.mark.parametrize("model", [Item, CachedItem])
async def test_a_read_leaves_the_find_many_as_it_was(database, name, model):
    query = model.find({"rank": {"$gte": 0}}).sort("rank")
    before = snapshot(query)

    await READS[name](query)
    await READS[name](query)

    assert snapshot(query) == before


async def test_an_uncached_read_leaves_the_find_many_as_it_was(database):
    query = Item.find({"rank": {"$gte": 0}}).sort("rank")
    before = snapshot(query)

    await READS["to_list"](query)
    await READS["to_list"](query)

    assert snapshot(query) == before


@pytest.mark.parametrize("model", [Item, CachedItem])
async def test_an_async_for_leaves_the_find_many_as_it_was(database, model):
    query = model.find().sort("rank")
    before = snapshot(query)

    seen = [item.rank async for item in query]

    assert seen == list(range(ROWS))
    assert snapshot(query) == before


@pytest.mark.parametrize("model", [Item, CachedItem])
async def test_awaiting_a_find_one_leaves_it_as_it_was(database, model):
    query = model.find_one({"rank": 1})
    before = snapshot(query)

    assert (await query).rank == 1
    assert (await query).rank == 1

    assert snapshot(query) == before


async def test_an_uncached_aggregation_leaves_it_as_it_was(database):
    query = Item.find().aggregate([{"$match": {"rank": {"$gte": 0}}}])
    before = snapshot(query)

    assert len(await query.to_list()) == ROWS
    assert len(await query.to_list()) == ROWS

    assert snapshot(query) == before


async def test_a_run_of_an_update_and_of_a_delete_leaves_them_as_they_were(
    database,
):
    update = Item.find({"rank": {"$lt": 2}}).update(Set({Item.tag: "x"}))
    before = snapshot(update)
    await update
    assert snapshot(update) == before

    delete = Item.find({"rank": {"$lt": 2}}).delete()
    before = snapshot(delete)
    await delete
    assert snapshot(delete) == before


async def test_two_loops_over_one_query_both_give_the_rows(database):
    query = Item.find().sort("rank")

    first = [item.rank async for item in query]
    second = [item.rank async for item in query]

    assert first == second == list(range(ROWS))


async def test_two_loops_over_a_links_query(database):
    owner = await Owner(name="o").insert()
    await Pet(name="p", owner=owner).insert()
    query = Pet.find(fetch_links=True)

    assert len([row async for row in query]) == 1
    assert len([row async for row in query]) == 1


async def test_two_loops_over_an_aggregation(database):
    query = Item.find().aggregate([{"$match": {}}])

    assert len([row async for row in query]) == ROWS
    assert len([row async for row in query]) == ROWS


async def test_a_loop_that_stops_early_does_not_spoil_the_next(database):
    query = Item.find().sort("rank")

    async for _ in query:
        break

    assert [i.rank async for i in query] == list(range(ROWS))
    assert [i.rank for i in await query.to_list()] == list(range(ROWS))

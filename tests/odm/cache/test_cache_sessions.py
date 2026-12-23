"""A read that gets a session does not take a result from the cache and does
not store one (docs odm/cache.md "Reads in a transaction"). A session with no
transaction is enough to prove it."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str
    n: int

    class Settings:
        use_cache = True


Read = Callable[[AsyncClientSession | None], Awaitable[int]]


async def find_one(session: AsyncClientSession | None) -> int:
    found = await Item.find_one(Item.name == "a", session=session)
    assert found is not None
    return found.n


async def find(session: AsyncClientSession | None) -> int:
    rows = await Item.find(Item.name == "a", session=session).to_list()
    return rows[0].n


async def aggregate(session: AsyncClientSession | None) -> int:
    rows = await Item.aggregate(
        [{"$match": {"name": "a"}}], session=session
    ).to_list()
    return rows[0]["n"]


async def total(session: AsyncClientSession | None) -> int:
    value: Any = await Item.find(Item.name == "a", session=session).sum(Item.n)
    return int(value)


READS: dict[str, Read] = {
    "find_one": find_one,
    "find": find,
    "aggregate": aggregate,
    "sum": total,
}


async def raw_set(value: int) -> None:
    await Item.get_pymongo_collection().update_many({}, {"$set": {"n": value}})


@pytest.mark.parametrize("kind", list(READS))
async def test_a_read_with_a_session_ignores_the_cache(kind):
    read = READS[kind]
    async with init(Item) as thrown:
        await Item(name="a", n=1).insert()
        async with thrown.client.start_session() as session:
            await read(None)
            await raw_set(2)

            assert await read(None) == 1
            assert await read(session) == 2


@pytest.mark.parametrize("kind", list(READS))
async def test_a_read_with_a_session_stores_nothing(kind):
    read = READS[kind]
    async with init(Item) as thrown:
        await Item(name="a", n=1).insert()
        async with thrown.client.start_session() as session:
            assert await read(session) == 1
            await raw_set(2)

            assert await read(None) == 2

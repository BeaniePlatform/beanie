"""The cache does not see a change made outside Beanie until `clear_cache()`
(docs odm/cache.md "What the cache does not see"); a class without a cache
and a view take the call too."""

import pytest

from beanie import Document, View
from tests.support.database import init

pytestmark = pytest.mark.feature


class Thing(Document):
    name: str
    n: int

    class Settings:
        use_cache = True


class Plain(Document):
    name: str


class ThingView(View):
    name: str
    n: int

    class Settings:
        source = Thing
        pipeline = [{"$match": {"n": {"$gte": 0}}}]
        use_cache = True


async def names() -> list[str]:
    return [t.name for t in await Thing.find(Thing.n >= 0).sort("n").to_list()]


async def test_clear_cache_makes_a_change_outside_beanie_visible():
    async with init(Thing):
        await Thing.insert_many([Thing(name=f"t{i}", n=i) for i in range(3)])
        before = await names()
        await Thing.get_pymongo_collection().update_many(
            {}, {"$set": {"name": "outside"}}
        )
        assert await names() == before

        await Thing.clear_cache()

        assert await names() == ["outside"] * 3


async def test_clear_cache_does_nothing_for_a_class_without_the_cache():
    async with init(Plain):
        assert await Plain.clear_cache() is None


async def test_clear_cache_works_on_a_view():
    async with init(Thing, ThingView, on_view_change="recreate"):
        await Thing.insert_many([Thing(name=f"t{i}", n=i) for i in range(3)])
        assert len(await ThingView.find_all().to_list()) == 3
        await Thing.get_pymongo_collection().insert_one(
            {"name": "raw", "n": 5}
        )
        assert len(await ThingView.find_all().to_list()) == 3

        await ThingView.clear_cache()

        assert len(await ThingView.find_all().to_list()) == 4

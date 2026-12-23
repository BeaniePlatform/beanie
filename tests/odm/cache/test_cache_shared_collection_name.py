"""Classes that share a collection name (docs odm/cache.md and
odm/multiple-databases.md "Cache"): a write invalidates the cache of a class
only in a database the class works in. A class family on one collection shares
its invalidation; a class set up in a later `init_beanie` for another database
is never touched by writes in the first database."""

import datetime as dt

import pytest

from beanie import Document
from beanie.cache import LRUCache
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature

MINUTE = dt.timedelta(minutes=1)


class RecordingCache(LRUCache):
    """The bundled cache that also remembers which scopes it was told to
    invalidate."""

    def __init__(self) -> None:
        super().__init__(10, MINUTE)
        self.invalidated: list[str] = []

    async def invalidate(self, scope: str) -> None:
        self.invalidated.append(scope)
        await super().invalidate(scope)


first_cache = RecordingCache()
second_cache = RecordingCache()


class Article(Document):
    title: str

    class Settings:
        name = "articles"
        use_cache = True
        cache_backend = first_cache


class ArticleCopy(Document):
    title: str

    class Settings:
        name = "articles"
        use_cache = True
        cache_backend = second_cache


root_cache = RecordingCache()


class Vehicle(Document):
    title: str

    class Settings:
        name = "vehicles"
        is_root = True
        use_cache = True
        cache_backend = root_cache


class Car(Vehicle):
    pass


async def test_a_write_in_another_database_does_not_touch_the_cache_of_the_first():
    first_cache.invalidated.clear()
    second_cache.invalidated.clear()
    async with (
        init(Article),
        scratch_database("second") as second_database,
    ):
        await Article(title="one").insert()
        await init_on(second_database, ArticleCopy)
        first_cache.invalidated.clear()

        await ArticleCopy(title="other").insert()

        assert first_cache.invalidated == []
        assert second_cache.invalidated == [f"{second_database.name}.articles"]


async def test_a_write_of_the_first_class_does_not_touch_the_cache_of_the_second():
    first_cache.invalidated.clear()
    second_cache.invalidated.clear()
    async with (
        init(Article),
        scratch_database("second") as second_database,
    ):
        await init_on(second_database, ArticleCopy)
        second_cache.invalidated.clear()

        await Article(title="one").insert()

        assert second_cache.invalidated == []
        assert len(first_cache.invalidated) == 1


async def test_a_class_family_on_one_collection_shares_invalidation():
    root_cache.invalidated.clear()
    async with init(Vehicle, Car) as database:
        await Car(title="one").insert()
        root_cache.invalidated.clear()

        await Car(title="two").insert()

        scope = f"{database.name}.vehicles"
        assert root_cache.invalidated == [scope]

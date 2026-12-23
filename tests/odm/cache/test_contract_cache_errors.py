"""`clear_cache()` raises `CacheBackendError` when the backend of a model
fails (docs odm/cache.md "A write through Beanie clears the cache"): the error
of the backend is its cause, the hint says what to do, and the call returns
normally once the backend works again."""

from typing import Any

import pytest
from aiomcache import Client
from redis.asyncio import Redis
from valkey.asyncio import Valkey

from beanie import Document
from beanie.cache import CacheBackend, CacheRead
from beanie.cache.memcached import MemcachedCache
from beanie.cache.redis import RedisCache
from beanie.cache.valkey import ValkeyCache
from beanie.exceptions import CacheBackendError
from tests.support.database import init
from tests.support.servers import LOCALHOST, closed_port, closed_url

pytestmark = pytest.mark.contract


class Down(Exception):
    """What a broken network backend raises."""


class FlakyBackend(CacheBackend):
    def __init__(self) -> None:
        self.fail = False
        self.cleared: list[str] = []

    async def get(self, scope: str, key: str) -> CacheRead:
        return CacheRead(None, 0)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        return None

    async def invalidate(self, scope: str) -> None:
        self.cleared.append(scope)
        if self.fail:
            raise Down("the cache server went away")


backend = FlakyBackend()


class Thing(Document):
    name: str = ""

    class Settings:
        use_cache = True
        cache_backend = backend


@pytest.fixture(autouse=True)
def a_working_backend():
    backend.fail = False
    backend.cleared.clear()


async def test_clear_cache_raises_with_the_error_of_the_backend_as_its_cause():
    async with init(Thing) as thrown:
        backend.fail = True
        try:
            raise ValueError("unrelated")
        except ValueError:
            with pytest.raises(CacheBackendError) as caught:
                await Thing.clear_cache()

        scope = f"{thrown.name}.Thing"
        assert str(caught.value) == (
            f"The cache backend failed to invalidate '{scope}' "
            "(Down: the cache server went away)."
        )
        assert caught.value.beanie_hint == (
            f"Cached results of '{scope}' may be stale until the backend "
            "works again: fix it, then call the clear_cache method of the "
            "model."
        )
        assert caught.value.beanie_code == "cache_backend"
        assert isinstance(caught.value.__cause__, Down)


async def test_clear_cache_returns_when_the_backend_works_again():
    async with init(Thing) as thrown:
        backend.fail = True
        with pytest.raises(CacheBackendError):
            await Thing.clear_cache()
        backend.fail = False
        backend.cleared.clear()

        assert await Thing.clear_cache() is None
        assert backend.cleared == [f"{thrown.name}.Thing"]


class RedisCatalog(Document):
    name: str = ""

    class Settings:
        use_cache = True
        cache_backend = RedisCache(Redis.from_url(closed_url("redis")))


class ValkeyCatalog(Document):
    name: str = ""

    class Settings:
        use_cache = True
        cache_backend = ValkeyCache(Valkey.from_url(closed_url("redis")))


class MemcachedCatalog(Document):
    name: str = ""

    class Settings:
        use_cache = True
        cache_backend = MemcachedCache(Client(LOCALHOST, closed_port()))


DOWN_SERVER_MODELS = [
    pytest.param(RedisCatalog, id="redis"),
    pytest.param(ValkeyCatalog, id="valkey"),
    pytest.param(MemcachedCatalog, id="memcached"),
]


@pytest.mark.parametrize("model", DOWN_SERVER_MODELS)
async def test_clear_cache_raises_cache_backend_error_for_down_server_backends(
    model,
):
    async with init(model) as db:
        with pytest.raises(CacheBackendError) as caught:
            await model.clear_cache()

        scope = f"{db.name}.{model.beanie_model.settings.name}"
        assert f"The cache backend failed to invalidate '{scope}'" in str(
            caught.value
        )
        assert caught.value.beanie_hint == (
            f"Cached results of '{scope}' may be stale until the backend "
            "works again: fix it, then call the clear_cache method of the "
            "model."
        )
        assert caught.value.beanie_code == "cache_backend"
        assert caught.value.__cause__ is not None


@pytest.mark.parametrize("model", DOWN_SERVER_MODELS)
async def test_normal_reads_and_writes_succeed_when_server_backend_is_down(
    model,
):
    async with init(model):
        doc = await model(name="before").insert()
        found = await model.find().to_list()
        assert [row.name for row in found] == ["before"]

        await doc.set({model.name: "after"})
        updated = await model.find().to_list()
        assert [row.name for row in updated] == ["after"]

        with pytest.raises(CacheBackendError):
            await model.clear_cache()

"""When a cache server does not do what it should (docs batteries/cache.md
"What is stored"): a version key that is gone right after it was added is a
miss with no version, and a store without a version is skipped. A real server
cannot lose a key on purpose, so these two cases use a client class of the
test that has the methods of the client protocol."""

import logging
from typing import Any

import pytest

from beanie.cache.memcached import MemcachedCache
from beanie.cache.redis import RedisCache

pytestmark = pytest.mark.feature

SCOPE = "things"


class Keyless:
    """A client of a server that forgets every key at once (an eviction
    between the write and the read)."""

    def get_connection_kwargs(self) -> dict[str, Any]:
        return {}

    async def get(self, name: Any) -> None:
        return None

    async def mget(self, keys: Any) -> list[None]:
        return [None for _ in keys]

    async def set(self, name: Any, value: Any, **options: Any) -> None:
        return None

    async def pexpire(self, name: Any, time: Any) -> None:
        return None

    async def aclose(self) -> None:
        return None


class Memory(Keyless):
    """A small working server."""

    def __init__(self) -> None:
        self.stored: dict[Any, Any] = {}

    async def get(self, name: Any) -> Any:
        return self.stored.get(name)

    async def mget(self, keys: Any) -> list[Any]:
        return [self.stored.get(key) for key in keys]

    async def set(
        self, name: Any, value: Any, *, nx: bool = False, **options: Any
    ) -> Any:
        if nx and name in self.stored:
            return None
        self.stored[name] = value.encode() if isinstance(value, str) else value
        return True


async def test_a_version_key_that_is_gone_right_after_it_was_written_is_a_miss(
    caplog,
):
    cache = RedisCache(Keyless())

    with caplog.at_level(logging.WARNING, logger="beanie.cache"):
        read = await cache.get(SCOPE, "k")

    assert read.value is None
    assert read.version is None
    assert "the version key is gone right after add" in caplog.text


async def test_a_store_without_a_version_is_skipped():
    memory = Memory()
    cache = RedisCache(memory)

    await cache.set(SCOPE, "k", {"a": 1}, None)

    assert (await cache.get(SCOPE, "k")).value is None
    assert [k for k in memory.stored if not k.endswith(":version")] == []


async def test_a_working_invalidate_rotates_version_and_resets_outage_warning(
    caplog,
):
    class FlakyReadMemory(Memory):
        def __init__(self) -> None:
            super().__init__()
            self.fail_reads = False

        async def mget(self, keys: Any) -> list[Any]:
            if self.fail_reads:
                raise ConnectionError("read path down")
            return await super().mget(keys)

    memory = FlakyReadMemory()
    cache = RedisCache(memory)

    first = await cache.get(SCOPE, "k")
    await cache.set(SCOPE, "k", [{"a": 1}], first.version)
    assert (await cache.get(SCOPE, "k")).value == [{"a": 1}]

    memory.fail_reads = True
    with caplog.at_level(logging.DEBUG, logger="beanie.cache"):
        await cache.get(SCOPE, "k")
        await cache.invalidate(SCOPE)
        await cache.get(SCOPE, "k")

    levels = [r.levelname for r in caplog.records if r.name == "beanie.cache"]
    assert levels == ["WARNING", "WARNING"]

    memory.fail_reads = False
    after = await cache.get(SCOPE, "k")
    assert after.value is None
    assert after.version != first.version


class BuggyRespClient(Memory):
    """A client that passes construction validation but hits an AttributeError
    at runtime (programming bug, not a server outage)."""

    async def mget(self, keys: Any) -> list[Any]:
        raise AttributeError("broken resp mget")

    async def set(
        self, name: Any, value: Any, *, nx: bool = False, **options: Any
    ) -> Any:
        raise AttributeError("broken resp set")


class BuggyMemcachedClient:
    """A Memcached client that passes construction validation but hits an
    AttributeError at runtime."""

    async def multi_get(self, *keys: Any) -> tuple[None, None]:
        raise AttributeError("broken memcached multi_get")

    async def get(self, key: Any, default: Any = None) -> None:
        return None

    async def add(self, key: Any, value: Any, exptime: int = 0) -> None:
        return None

    async def set(self, key: Any, value: Any, exptime: int = 0) -> None:
        raise AttributeError("broken memcached set")

    async def touch(self, key: Any, exptime: int) -> None:
        return None

    async def close(self) -> None:
        return None


async def test_attribute_error_in_resp_client_is_not_swallowed_as_a_miss():
    cache = RedisCache(BuggyRespClient())

    with pytest.raises(AttributeError, match="broken resp mget"):
        await cache.get(SCOPE, "k")

    with pytest.raises(AttributeError, match="broken resp set"):
        await cache.set(SCOPE, "k", {"a": 1}, "v1")

    with pytest.raises(AttributeError, match="broken resp set"):
        await cache.invalidate(SCOPE)


async def test_attribute_error_in_memcached_client_is_not_swallowed_as_a_miss():
    cache = MemcachedCache(BuggyMemcachedClient())

    with pytest.raises(AttributeError, match="broken memcached multi_get"):
        await cache.get(SCOPE, "k")

    with pytest.raises(AttributeError, match="broken memcached set"):
        await cache.set(SCOPE, "k", {"a": 1}, "v1")

    with pytest.raises(AttributeError, match="broken memcached set"):
        await cache.invalidate(SCOPE)

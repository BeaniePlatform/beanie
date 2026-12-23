"""The cache servers (docs batteries/cache.md): what `RedisCache`,
`ValkeyCache` and `MemcachedCache` store and return, how a clearing and the
version of a scope work, how long the keys live, and that a model with a
server as its backend is served from it. Needs the servers of the
environment (marker `cache_server`)."""

import asyncio
import datetime as dt
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from bson import ObjectId
from redis.cluster import key_slot

from beanie import Document
from beanie.cache import LRUCache
from beanie.fields import Link
from tests.support.cache_servers import (
    RESP_KINDS,
    Server,
    ServerKind,
    open_server,
    unique_namespace,
)
from tests.support.database import init

pytestmark = [pytest.mark.feature, pytest.mark.cache_server]

SCOPE = "things"


async def server_of(kind: ServerKind) -> AsyncIterator[Server]:
    async with open_server(kind) as server:
        yield server


@pytest.fixture(params=list(ServerKind), ids=lambda kind: kind.value)
async def server(request) -> AsyncIterator[Server]:
    async for found in server_of(request.param):
        yield found


@pytest.fixture(params=list(RESP_KINDS), ids=lambda kind: kind.value)
async def resp_server(request) -> AsyncIterator[Server]:
    async for found in server_of(request.param):
        yield found


@pytest.fixture
async def memcached() -> AsyncIterator[Server]:
    async for found in server_of(ServerKind.MEMCACHED):
        yield found


def key(*parts: Any) -> str:
    return LRUCache.create_key(*parts)


async def fetch(backend: Any, name: str, scope: str = SCOPE) -> Any:
    return (await backend.get(scope, name)).value


async def put(backend: Any, name: str, value: Any, scope: str = SCOPE) -> None:
    """What a query does: read (the version), run, store under that version."""
    read = await backend.get(scope, name)
    await backend.set(scope, name, value, read.version)


async def test_a_miss_returns_none_and_a_version(server):
    read = await server.cache().get(SCOPE, key("nothing", "here"))

    assert read.value is None
    assert read.version is not None


@pytest.mark.parametrize(
    "value",
    [
        {"_id": ObjectId(), "name": "a", "tags": ["x", "y"], "n": 3},
        [
            {
                "_id": ObjectId(),
                "when": dt.datetime(2025, 1, 1, 12, 30),
                "nested": {"a": [1, 2, {"b": None}]},
            }
            for _ in range(3)
        ],
        [],
    ],
    ids=["one document", "a list of documents", "an empty list"],
)
async def test_a_result_that_was_stored_comes_back_also_when_it_is_empty(
    server, value
):
    backend = server.cache()

    await put(backend, key("one"), value)

    assert await fetch(backend, key("one")) == value


async def test_a_second_store_replaces_the_first(server):
    backend = server.cache()

    await put(backend, key("overwrite"), {"v": 1})
    await put(backend, key("overwrite"), {"v": 2})

    assert await fetch(backend, key("overwrite")) == {"v": 2}


async def test_a_value_that_is_not_a_raw_document_is_not_cached(server):
    backend = server.cache()

    await put(backend, key("model"), object())

    assert await fetch(backend, key("model")) is None


async def test_an_entry_expires(server):
    backend = server.cache()
    await put(backend, key("expiring"), {"v": 1})
    assert await fetch(backend, key("expiring")) == {"v": 1}

    # poll rather than sleep once: container clocks are not perfectly steady
    for _ in range(40):
        await asyncio.sleep(0.25)
        if await fetch(backend, key("expiring")) is None:
            break

    assert await fetch(backend, key("expiring")) is None


async def test_namespaces_isolate_identical_keys(server):
    first = server.cache(namespace=unique_namespace())
    second = server.cache(namespace=unique_namespace())

    await put(first, key("shared"), {"owner": "first"})

    assert await fetch(second, key("shared")) is None
    assert await fetch(first, key("shared")) == {"owner": "first"}


async def test_a_clearing_makes_every_stored_result_of_the_scope_a_miss(
    server,
):
    backend = server.cache()
    await put(backend, key("a"), {"v": 1})
    await put(backend, key("b"), [{"v": 2}])

    await backend.invalidate(SCOPE)
    assert await fetch(backend, key("a")) is None
    assert await fetch(backend, key("b")) is None

    await put(backend, key("a"), {"v": 3})
    assert await fetch(backend, key("a")) == {"v": 3}


async def test_every_clearing_gives_a_version_never_used_before(server):
    backend = server.cache()
    seen = [(await backend.get(SCOPE, key("v"))).version]

    for _ in range(3):
        await backend.invalidate(SCOPE)
        seen.append((await backend.get(SCOPE, key("v"))).version)

    assert len(set(seen)) == 4


async def test_the_clearing_of_a_scope_does_not_touch_another_scope(server):
    backend = server.cache()
    await put(backend, key("scoped"), {"v": 1}, scope="first")
    await put(backend, key("scoped"), {"v": 2}, scope="second")

    await backend.invalidate("first")

    assert await fetch(backend, key("scoped"), "first") is None
    assert await fetch(backend, key("scoped"), "second") == {"v": 2}


async def test_a_result_stored_with_an_old_version_is_never_returned(server):
    """The query read the version, a write cleared, the query stored."""
    backend = server.cache()
    read = await backend.get(SCOPE, key("late"))

    await backend.invalidate(SCOPE)
    await backend.set(SCOPE, key("late"), {"old": True}, read.version)

    assert await fetch(backend, key("late")) is None


async def test_a_version_key_that_the_server_lost_never_brings_old_results_back(
    server,
):
    backend = server.cache()
    await put(backend, key("evicted"), {"v": 1})
    lost = await server.version_key(backend)
    await server.delete(lost)

    assert await fetch(backend, key("evicted")) is None

    await put(backend, key("evicted"), {"v": 2})
    assert await fetch(backend, key("evicted")) == {"v": 2}
    await server.delete(await server.version_key(backend))
    assert await fetch(backend, key("evicted")) is None


async def test_a_scope_name_with_odd_characters_works(server):
    backend = server.cache()
    scope = "my collection: with/odd chars"
    await put(backend, key("odd"), {"v": 1}, scope=scope)
    assert await fetch(backend, key("odd"), scope) == {"v": 1}

    await backend.invalidate(scope)

    assert await fetch(backend, key("odd"), scope) is None


async def test_two_backends_on_one_server_share_the_version(server):
    namespace = unique_namespace()
    first = server.cache(namespace=namespace)
    second = server.cache(namespace=namespace)
    await put(first, key("shared-version"), {"v": 1})
    assert await fetch(second, key("shared-version")) == {"v": 1}

    await second.invalidate(SCOPE)

    assert await fetch(first, key("shared-version")) is None


async def test_the_entry_key_and_the_version_key_of_a_scope_share_a_slot(
    resp_server,
):
    backend = resp_server.cache()
    await put(backend, key("slot"), {"v": 1})

    keys = await resp_server.keys_of(backend)
    entry = next(k for k in keys if not k.endswith(b":version"))
    version = await resp_server.version_key(backend)

    assert key_slot(entry) == key_slot(version)
    assert entry != version


async def test_the_version_key_of_a_resp_server_lives_twice_as_long_as_an_entry(
    resp_server,
):
    backend = resp_server.cache(expiration_time=timedelta(seconds=30))
    await put(backend, key("life"), {"v": 1})
    version_key = await resp_server.version_key(backend)
    entry = next(
        k for k in await resp_server.keys_of(backend) if k != version_key
    )

    version_ms = await resp_server.client.pttl(version_key)
    entry_ms = await resp_server.client.pttl(entry)

    assert 45_000 < version_ms <= 60_000
    assert 20_000 < entry_ms <= 30_000


async def test_storing_an_entry_renews_the_lifetime_of_the_version(
    resp_server,
):
    backend = resp_server.cache(expiration_time=timedelta(seconds=2))
    read = await backend.get(SCOPE, "k")
    await asyncio.sleep(1.2)
    version_key = await resp_server.version_key(backend)
    before = await resp_server.client.pttl(version_key)

    await backend.set(SCOPE, "k", {"a": 1}, read.version)

    assert await resp_server.client.pttl(version_key) > before + 300
    assert (await backend.get(SCOPE, "k")).value == {"a": 1}


async def test_reading_a_live_version_does_not_renew_it_on_a_resp_server(
    resp_server,
):
    backend = resp_server.cache(expiration_time=timedelta(seconds=2))
    await backend.get(SCOPE, "k")
    await asyncio.sleep(1.0)
    version_key = await resp_server.version_key(backend)
    before = await resp_server.client.pttl(version_key)

    await backend.get(SCOPE, "k")

    assert await resp_server.client.pttl(version_key) <= before


async def disappears(memcached: Server, key: Any, deadline: float) -> bool:
    """Poll until the server no longer has `key`; False when it is still
    there at the deadline (seconds)."""
    limit = asyncio.get_running_loop().time() + deadline
    while asyncio.get_running_loop().time() < limit:
        if await memcached.client.get(key) is None:
            return True
        await asyncio.sleep(0.25)
    return False


@pytest.mark.slow
async def test_the_version_key_of_memcached_expires(memcached):
    # the key is made at once; the test waits for its end up to a deadline
    # that is many times the lifetime, so no clock margin decides the result
    backend = memcached.cache(expiration_time=timedelta(seconds=2))
    await backend.get(SCOPE, "k")
    version_key = await memcached.version_key(backend)
    assert await memcached.client.get(version_key) is not None
    assert await disappears(memcached, version_key, deadline=30)

    await backend.invalidate(SCOPE)

    assert await memcached.client.get(version_key) is not None
    assert await disappears(memcached, version_key, deadline=30)


@pytest.mark.slow
async def test_storing_an_entry_keeps_the_version_of_memcached_alive(
    memcached,
):
    # the version lives 10 s; the store at 6 s renews it for 10 s more. At
    # 12 s the key is 2 s past its first end and 4 s before its second end.
    backend = memcached.cache(expiration_time=timedelta(seconds=5))
    read = await backend.get(SCOPE, "k")
    await asyncio.sleep(6.0)
    await backend.set(SCOPE, "k", {"a": 1}, read.version)
    await asyncio.sleep(6.0)

    version_key = await memcached.version_key(backend)
    assert await memcached.client.get(version_key) is not None


@pytest.mark.slow
async def test_reading_a_live_version_does_not_renew_it_on_memcached(
    memcached,
):
    # the version lives 8 s; a read at 5 s gives the same version. At 10 s
    # the key is 2 s past its end; a read that renewed it would keep it
    # until 13 s.
    backend = memcached.cache(expiration_time=timedelta(seconds=4))
    first = await backend.get(SCOPE, "k")
    await asyncio.sleep(5.0)
    assert (await backend.get(SCOPE, "k")).version == first.version
    await asyncio.sleep(5.0)

    assert (await backend.get(SCOPE, "k")).version != first.version


class Thing(Document):
    name: str
    value: int


class Owner(Document):
    name: str


class Pet(Document):
    name: str
    owner: Link[Owner]


def thing_with(backend: Any) -> type[Document]:
    """A `Thing` class that keeps its results on `backend`."""

    class CachedThing(Thing):
        class Settings:
            use_cache = True
            cache_backend = backend

    return CachedThing


def pet_with(backend: Any) -> type[Document]:
    class CachedPet(Pet):
        class Settings:
            use_cache = True
            cache_backend = backend

    return CachedPet


async def test_a_find_and_a_find_one_are_served_from_the_server(server):
    backend = server.cache(expiration_time=timedelta(minutes=1))
    cached = thing_with(backend)
    async with init(cached):
        await cached(name="a", value=1).insert()
        first = await cached.find(cached.name == "a").to_list()
        await cached.find_one(cached.name == "a")
        await cached.get_pymongo_collection().update_many(
            {}, {"$set": {"value": 99}}
        )

        again = await cached.find(cached.name == "a").to_list()
        fresh = await cached.find(
            cached.name == "a", ignore_cache=True
        ).to_list()
        one = await cached.find_one(cached.name == "a")

    assert [first[0].value, again[0].value, fresh[0].value] == [1, 1, 99]
    assert one is not None
    assert one.value == 1


async def test_a_read_with_links_is_served_from_the_server(server):
    backend = server.cache(expiration_time=timedelta(minutes=1))
    cached = pet_with(backend)
    async with init(Owner, cached):
        owner = await Owner(name="Ann").insert()
        await cached(name="Rex", owner=owner).insert()
        first = await cached.find(fetch_links=True).to_list()
        first_one = await cached.find_one(
            cached.name == "Rex", fetch_links=True
        )
        await Owner.get_pymongo_collection().update_many(
            {}, {"$set": {"name": "Bob"}}
        )

        many = await cached.find(fetch_links=True).to_list()
        one = await cached.find_one(cached.name == "Rex", fetch_links=True)
        fresh = await cached.find(
            fetch_links=True, ignore_cache=True
        ).to_list()

    assert first[0].owner.name == "Ann"
    assert first_one.owner.name == "Ann"
    assert isinstance(many[0].owner, Owner)
    assert many[0].owner.name == "Ann"
    assert one.owner.name == "Ann"
    assert fresh[0].owner.name == "Bob"

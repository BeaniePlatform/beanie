"""The default cache, `LRUCache` (docs odm/cache.md "Turn it on" and "Another
place for the cache"): the key of a query, the version a clearing gives to a
scope, the types and BSON options of a stored result, the copy of what the
caller gives and gets, the bound number of scopes, and a capacity of zero."""

import datetime as dt
from typing import Any

import bson
import pytest
from bson import Binary, CodecOptions, Decimal128, Int64, ObjectId

from beanie import Document
from beanie.cache import CacheBackend, CacheRead, LRUCache
from tests.support.database import init

pytestmark = pytest.mark.unit

MINUTE = dt.timedelta(minutes=1)


def lru(**options: Any) -> LRUCache:
    return LRUCache(10, MINUTE, **options)


async def store(cache: LRUCache, value: Any, scope: str = "s") -> None:
    """What a query does: read (the version), run, store under that version."""
    read = await cache.get(scope, "k")
    await cache.set(scope, "k", value, read.version)


async def stored(cache: LRUCache, scope: str = "s") -> Any:
    return (await cache.get(scope, "k")).value


def test_the_bundled_cache_is_a_cache_backend_and_a_read_is_a_tuple():
    assert isinstance(lru(), CacheBackend)
    assert CacheRead(None, 1).version == 1
    assert tuple(CacheRead(None, "v")) == (None, "v")


async def test_a_miss_has_no_value_and_a_version():
    read = await lru().get("db.c", "k")

    assert read.value is None
    assert read.version is not None


def test_a_key_has_a_fixed_length_and_is_safe_for_network_backends():
    key = LRUCache.create_key(
        "collection", {"field": "x" * 5000, "other": [1, 2, 3]}, None
    )

    assert len(key) == 64
    assert key.isascii()
    assert key.isalnum()


def test_a_key_is_the_same_for_the_same_arguments_and_differs_otherwise():
    assert LRUCache.create_key({"a": 1}) == LRUCache.create_key({"a": 1})
    assert LRUCache.create_key({"a": 1}) != LRUCache.create_key({"a": "1"})
    assert LRUCache.create_key("ab", "c") != LRUCache.create_key("a", "bc")
    # an argument that differs only in the last position counts too
    assert LRUCache.create_key("same", "x") != LRUCache.create_key("same", "y")


async def test_a_clearing_gives_the_scope_a_version_never_used_before():
    cache = lru()
    first = (await cache.get("s", "k")).version
    await cache.set("s", "k", [{"a": 1}], first)
    assert await stored(cache) == [{"a": 1}]

    await cache.invalidate("s")
    after = await cache.get("s", "k")
    await cache.set("s", "k", [{"a": 2}], first)

    assert after.value is None
    assert after.version != first
    assert await stored(cache) is None
    versions = {first, after.version}
    for _ in range(3):
        await cache.invalidate("s")
        versions.add((await cache.get("s", "k")).version)
    assert len(versions) == 5


async def test_a_clearing_scans_nothing_the_old_entry_goes_when_it_is_read():
    cache = lru()
    await store(cache, [{"v": 1}], scope="first")
    await store(cache, [{"v": 2}], scope="second")

    await cache.invalidate("first")

    assert set(cache.cache) == {("first", "k"), ("second", "k")}
    assert await stored(cache, "first") is None
    assert set(cache.cache) == {("second", "k")}


async def test_an_old_result_of_a_cleared_scope_counts_against_the_capacity():
    """The documented cost of a clearing that scans nothing: the old result
    stays until it is read or is the least recently used, so a live result
    can be dropped before it."""
    cache = LRUCache(2, MINUTE)
    await store(cache, [{"v": 1}], scope="first")
    await store(cache, [{"v": 2}], scope="second")
    assert await stored(cache, "first") == [{"v": 1}]  # first is newest now
    await cache.invalidate("first")

    read = await cache.get("second", "other")
    await cache.set("second", "other", [{"v": 3}], read.version)

    assert await stored(cache, "second") is None
    assert (await cache.get("second", "other")).value == [{"v": 3}]


async def test_the_clearing_of_one_scope_leaves_the_other_scope_alone():
    cache = lru()
    await store(cache, [{"v": 1}], scope="first")
    await store(cache, [{"v": 2}], scope="second")

    await cache.invalidate("first")

    assert await stored(cache, "first") is None
    assert await stored(cache, "second") == [{"v": 2}]


async def test_two_caches_do_not_clear_each_other():
    one, two = lru(), lru()
    await store(one, [{"a": 1}], scope="db.t")
    await store(two, [{"a": 1}], scope="db.t")

    await one.invalidate("db.t")

    assert await stored(one, "db.t") is None
    assert await stored(two, "db.t") == [{"a": 1}]


async def test_what_the_caller_gives_and_gets_is_a_copy():
    cache = lru()
    value = [{"name": "a", "tags": ["x"]}]
    await store(cache, value)
    value[0]["tags"].append("y")

    first = await stored(cache)
    second = await stored(cache)

    assert first == [{"name": "a", "tags": ["x"]}]
    assert second == first
    assert first is not second
    assert first[0] is not second[0]


async def test_the_types_of_a_result_are_kept():
    value = [
        {
            "_id": ObjectId(),
            "when": dt.datetime(2025, 1, 2, 3, 4, 5, 123000),
            "money": Decimal128("12.50"),
            "big": Int64(2**40),
            "blob": Binary(b"abc", 5),
            "raw": b"plain",
            "nested": {"list": [1, 2.5, "x", None, {"a": True}]},
        }
    ]
    cache = lru()
    await store(cache, value)

    assert await stored(cache) == value


async def test_a_result_is_decoded_with_the_options_the_cache_was_built_with():
    aware = dt.datetime(2025, 1, 2, tzinfo=dt.UTC)
    cache = lru(codec_options=CodecOptions(tz_aware=True))
    await store(cache, [{"when": aware}])

    result = await stored(cache)

    assert result[0]["when"] == aware
    assert result[0]["when"].tzinfo is not None


async def test_a_value_bson_cannot_hold_is_copied_instead():
    value = [{"unique": {1, 2, 3}}]
    cache = lru()
    await store(cache, value)

    result = await stored(cache)

    assert result == value
    assert result[0]["unique"] is not value[0]["unique"]


class Basket(Document):
    name: str
    extra: Any = None


async def test_a_parsed_model_is_copied():
    async with init(Basket):
        model = Basket(name="m", extra={"deep": [1]})
        cache = lru()
        await store(cache, model)

        result = await stored(cache)

    assert result == model
    assert result is not model
    assert result.extra is not model.extra


@pytest.mark.parametrize("capacity", [0, -1])
async def test_a_capacity_of_zero_or_less_stores_nothing(capacity):
    cache = LRUCache(capacity, MINUTE)

    await store(cache, [{"a": 1}])

    assert await stored(cache) is None


async def test_a_capacity_of_one_keeps_the_last_entry():
    cache = LRUCache(1, MINUTE)
    version = (await cache.get("s", "first")).version
    await cache.set("s", "first", [{"a": 1}], version)
    await cache.set("s", "second", [{"a": 2}], version)

    assert (await cache.get("s", "first")).value is None
    assert (await cache.get("s", "second")).value == [{"a": 2}]


def small_cache(limit: int) -> LRUCache:
    class Small(LRUCache):
        _MAX_SCOPES = limit

    return Small(100, dt.timedelta(minutes=5))


def test_max_scopes_is_private_on_lru_cache():
    assert not hasattr(LRUCache, "MAX_SCOPES")
    assert isinstance(LRUCache._MAX_SCOPES, int)
    assert LRUCache._MAX_SCOPES > 0


async def test_a_read_taken_before_a_forgotten_clearing_is_not_stored():
    cache = small_cache(2)
    read = await cache.get("db.a", "k")
    await cache.invalidate("db.a")
    for number in range(10):
        await cache.invalidate(f"db.x{number}")

    await cache.set("db.a", "k", {"old": 1}, read.version)

    assert await stored(cache, "db.a") is None


async def test_an_entry_stored_before_a_forgotten_scope_is_not_served():
    cache = small_cache(2)
    await store(cache, {"v": 1}, scope="db.a")
    assert await stored(cache, "db.a") == {"v": 1}

    for number in range(10):
        await cache.invalidate(f"db.x{number}")

    assert await stored(cache, "db.a") is None


async def test_a_scope_whose_codec_was_forgotten_is_not_cached():
    cache = small_cache(1)
    cache.bind_codec_options("db.a", CodecOptions(tz_aware=True))
    cache.bind_codec_options("db.b", CodecOptions(tz_aware=True))

    await store(cache, {"v": 1}, scope="db.a")

    assert await stored(cache, "db.a") is None


@pytest.mark.parametrize("limit", [1, 2])
async def test_a_small_working_set_keeps_its_results(limit):
    cache = small_cache(limit)
    cache.bind_codec_options("db.a", bson.DEFAULT_CODEC_OPTIONS)

    await store(cache, {"v": 1}, scope="db.a")

    assert await stored(cache, "db.a") == {"v": 1}

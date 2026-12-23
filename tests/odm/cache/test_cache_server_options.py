"""The options of the cache servers (docs batteries/cache.md "Options" and
"Limits"): the classes are cache backends, a client that decodes the answers
is refused, and the namespace and the expiration time have limits. Every case
builds the cache on a client object that is never connected."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from aiomcache import Client
from redis.asyncio import Redis
from valkey.asyncio import Valkey

from beanie.cache import CacheBackend
from beanie.cache._versioned import VersionedCache
from beanie.cache.memcached import MemcachedCache
from beanie.cache.redis import RedisCache
from beanie.cache.valkey import ValkeyCache
from beanie.exceptions import CacheError
from tests.support.servers import LOCALHOST, closed_port, closed_url

pytestmark = pytest.mark.unit


def redis_client(**options: Any) -> Redis:
    return Redis.from_url(closed_url("redis"), **options)


def valkey_client(**options: Any) -> Valkey:
    return Valkey.from_url(closed_url("redis"), **options)


def memcached_client() -> Client:
    return Client(LOCALHOST, closed_port())


RESP_CACHES = [
    pytest.param(RedisCache, redis_client, id="redis"),
    pytest.param(ValkeyCache, valkey_client, id="valkey"),
]


def test_the_three_classes_are_cache_backends():
    assert isinstance(RedisCache(redis_client()), CacheBackend)
    assert isinstance(ValkeyCache(valkey_client()), CacheBackend)
    assert isinstance(MemcachedCache(memcached_client()), CacheBackend)


def test_the_defaults_of_the_options():
    assert RedisCache(redis_client()).expiration_time == timedelta(minutes=10)
    assert RedisCache(redis_client()).namespace == "beanie:cache"
    assert ValkeyCache(valkey_client()).namespace == "beanie:cache"
    assert MemcachedCache(memcached_client()).expiration_time == timedelta(
        minutes=10
    )
    assert MemcachedCache(memcached_client()).namespace == "beanie"


@pytest.mark.parametrize("cache,make", RESP_CACHES)
def test_a_client_that_decodes_answers_is_refused_with_a_hint(cache, make):
    with pytest.raises(CacheError) as caught:
        cache(make(decode_responses=True))

    assert str(caught.value) == (
        "the client decodes the answers (decode_responses=True), but the "
        "cache stores BSON bytes"
    )
    assert caught.value.beanie_hint == (
        "Create the client without decode_responses, for example "
        "Redis.from_url(url)."
    )


@pytest.mark.parametrize("cache,make", RESP_CACHES)
@pytest.mark.parametrize("namespace", ["", "a{b", "a}b", "a b", "a\tb"])
def test_a_namespace_with_a_brace_or_whitespace_is_refused(
    cache, make, namespace
):
    with pytest.raises(CacheError) as caught:
        cache(make(), namespace=namespace)

    assert str(caught.value) == (
        "namespace must not be empty and must not hold braces or whitespace"
    )
    assert caught.value.beanie_hint == (
        "Braces are the hash tag of Redis Cluster; use a name such as "
        "'shop:product'."
    )


@pytest.mark.parametrize("cache,make", RESP_CACHES)
def test_a_namespace_with_a_colon_is_accepted(cache, make):
    assert cache(make(), namespace="ok:ns").namespace == "ok:ns"


@pytest.mark.parametrize(
    "namespace", ["", "has space", "x" * 200, "x" * 169, "\u00e9", "a\nb"]
)
def test_a_memcached_namespace_that_breaks_the_key_limits_is_refused(
    namespace,
):
    with pytest.raises(CacheError) as caught:
        MemcachedCache(memcached_client(), namespace=namespace)

    assert str(caught.value) == (
        "namespace must be printable ASCII without whitespace and at most "
        "168 characters"
    )
    assert caught.value.beanie_hint == (
        "Use letters, digits and punctuation only, for example "
        "namespace='shop'."
    )
    assert isinstance(caught.value, ValueError)


@pytest.mark.parametrize("namespace", ["x" * 168, "shop-product"])
def test_a_memcached_namespace_within_the_limits_is_accepted(namespace):
    cache = MemcachedCache(memcached_client(), namespace=namespace)

    assert cache.namespace == namespace


@pytest.mark.parametrize("cache,make", RESP_CACHES)
@pytest.mark.parametrize(
    "expiration",
    [timedelta(0), timedelta(seconds=-1)],
    ids=["zero", "negative"],
)
def test_a_resp_expiration_time_that_is_not_positive_is_refused(
    cache, make, expiration
):
    with pytest.raises(CacheError) as caught:
        cache(make(), expiration_time=expiration)

    assert str(caught.value) == "expiration_time must be positive"
    assert caught.value.beanie_hint == (
        "Pass a positive timedelta, for example "
        "expiration_time=timedelta(seconds=60)."
    )
    assert isinstance(caught.value, ValueError)


def test_a_memcached_expiration_time_that_is_not_positive_is_refused_like_resp():
    with pytest.raises(CacheError) as caught:
        MemcachedCache(memcached_client(), expiration_time=timedelta(0))

    assert str(caught.value) == "expiration_time must be positive"
    assert caught.value.beanie_hint == (
        "Pass a positive timedelta, for example "
        "expiration_time=timedelta(seconds=60)."
    )
    assert isinstance(caught.value, ValueError)


def test_a_memcached_expiration_time_beyond_thirty_days_is_refused():
    with pytest.raises(CacheError) as caught:
        MemcachedCache(memcached_client(), expiration_time=timedelta(days=31))

    assert str(caught.value) == "expiration_time must be at most 30 days"
    assert caught.value.beanie_hint == (
        "Pass a timedelta of 1 to 2592000 seconds, for example "
        "expiration_time=timedelta(seconds=60)."
    )
    assert isinstance(caught.value, ValueError)


class NoServer(VersionedCache):
    """A backend of the family that stores nothing: it has only what the
    family asks of a subclass."""

    async def _read_pair(self, scope, key):
        return None, None

    async def _add_version(self, scope, token):
        return None

    async def _write_entry(self, scope, key, raw):
        return None

    async def _write_version(self, scope, token):
        return None


@pytest.mark.parametrize(
    "expiration",
    [timedelta(0), timedelta(seconds=-1)],
    ids=["zero", "negative"],
)
def test_the_family_of_server_caches_refuses_an_expiration_time_once(
    expiration,
):
    with pytest.raises(CacheError) as caught:
        NoServer(expiration)

    assert str(caught.value) == "expiration_time must be positive"


def test_thirty_days_is_the_longest_memcached_expiration_time():
    cache = MemcachedCache(
        memcached_client(), expiration_time=timedelta(days=30)
    )

    assert cache.expiration_time == timedelta(days=30)


RESP_REQUIRED_METHODS = (
    "get_connection_kwargs",
    "mget",
    "get",
    "set",
    "pexpire",
    "aclose",
)

MEMCACHED_REQUIRED_METHODS = (
    "multi_get",
    "get",
    "add",
    "set",
    "touch",
    "close",
)


def _client_without(methods: tuple[str, ...], missing: str) -> Any:
    """A plain user client object that implements every protocol method except
    `missing`."""

    def _noop(*args: Any, **kwargs: Any) -> None:
        return None

    members: dict[str, Any] = {}
    for name in methods:
        if name == missing:
            continue
        members[name] = (
            (lambda: {}) if name == "get_connection_kwargs" else _noop
        )
    return SimpleNamespace(**members)


@pytest.mark.parametrize("cache,make", RESP_CACHES)
@pytest.mark.parametrize("missing", RESP_REQUIRED_METHODS)
def test_a_resp_client_missing_a_required_method_is_refused_with_a_hint(
    cache, make, missing
):
    with pytest.raises(CacheError) as caught:
        cache(_client_without(RESP_REQUIRED_METHODS, missing))

    assert missing in str(caught.value)
    assert caught.value.beanie_code == "cache"
    assert caught.value.beanie_hint is not None
    assert "RespClient" in caught.value.beanie_hint
    assert isinstance(caught.value, ValueError)


@pytest.mark.parametrize("cache,make", RESP_CACHES)
def test_a_resp_client_with_no_methods_lists_every_missing_method(cache, make):
    with pytest.raises(CacheError) as caught:
        cache(object())

    message = str(caught.value)
    for name in RESP_REQUIRED_METHODS:
        assert name in message
    assert caught.value.beanie_code == "cache"
    assert caught.value.beanie_hint is not None
    assert "RespClient" in caught.value.beanie_hint


@pytest.mark.parametrize("missing", MEMCACHED_REQUIRED_METHODS)
def test_a_memcached_client_missing_a_required_method_is_refused_with_a_hint(
    missing,
):
    with pytest.raises(CacheError) as caught:
        MemcachedCache(_client_without(MEMCACHED_REQUIRED_METHODS, missing))

    assert missing in str(caught.value)
    assert caught.value.beanie_code == "cache"
    assert caught.value.beanie_hint is not None
    assert "MemcachedClient" in caught.value.beanie_hint
    assert isinstance(caught.value, ValueError)


def test_a_memcached_client_with_no_methods_lists_every_missing_method():
    with pytest.raises(CacheError) as caught:
        MemcachedCache(object())

    message = str(caught.value)
    for name in MEMCACHED_REQUIRED_METHODS:
        assert name in message
    assert caught.value.beanie_code == "cache"
    assert caught.value.beanie_hint is not None
    assert "MemcachedClient" in caught.value.beanie_hint


def test_a_client_with_a_non_callable_method_is_refused():
    class NonCallableResp:
        def get_connection_kwargs(self) -> dict[str, Any]:
            return {}

        async def mget(self, keys: Any) -> Any:
            return [None, None]

        async def get(self, name: Any) -> Any:
            return None

        async def set(self, name: Any, value: Any, **options: Any) -> Any:
            return None

        pexpire = None

        async def aclose(self) -> Any:
            return None

    class NonCallableMemcached:
        async def multi_get(self, *keys: Any) -> Any:
            return (None, None)

        async def get(self, key: Any, default: Any = None) -> Any:
            return None

        async def add(self, key: Any, value: Any, exptime: int = 0) -> Any:
            return None

        async def set(self, key: Any, value: Any, exptime: int = 0) -> Any:
            return None

        touch = None

        async def close(self) -> Any:
            return None

    with pytest.raises(CacheError) as resp_err:
        RedisCache(NonCallableResp())
    assert "pexpire" in str(resp_err.value)
    assert resp_err.value.beanie_code == "cache"
    assert resp_err.value.beanie_hint is not None
    assert "RespClient" in resp_err.value.beanie_hint

    with pytest.raises(CacheError) as mc_err:
        MemcachedCache(NonCallableMemcached())
    assert "touch" in str(mc_err.value)
    assert mc_err.value.beanie_code == "cache"
    assert mc_err.value.beanie_hint is not None
    assert "MemcachedClient" in mc_err.value.beanie_hint

"""The real cache servers of the tests (marker `cache_server`): Redis, Valkey
and Memcached, found through the environment (`REDIS_URL`, `VALKEY_URL`,
`MEMCACHED_HOST` and `MEMCACHED_PORT`). A server that is not set or not
reachable skips the test; with BEANIE_REQUIRE_CACHE_BACKENDS set (CI starts the
three services) it fails instead.

`open_server(kind)` gives a `Server`: one real client, a way to make cache
backends on it (each with a namespace of its own, so tests never meet) and the
two things a test reads from the server itself, the key of a version and the
time it has to live.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from enum import StrEnum
from typing import Any, NoReturn
from uuid import uuid4

from aiomcache import Client as McClient

from tests.support.requirements import unmet

REQUIRE_VARIABLE = "BEANIE_REQUIRE_CACHE_BACKENDS"
EXPIRATION = timedelta(seconds=1)
VERSION_SUFFIX = ":version"


class ServerKind(StrEnum):
    REDIS = "redis"
    VALKEY = "valkey"
    MEMCACHED = "memcached"


RESP_KINDS = (ServerKind.REDIS, ServerKind.VALKEY)


def unreachable(kind: ServerKind, reason: str) -> NoReturn:
    """Skip the test, or fail it when CI demands the server."""
    message = f"{kind.value} server: {reason}"
    unmet(REQUIRE_VARIABLE, message, message)


def unique_namespace() -> str:
    return f"t{uuid4().hex[:10]}"


class RecordingMemcached(McClient):
    """The real client of Memcached; it also remembers the keys it was given
    (a Memcached server cannot list its keys)."""

    def __init__(self, host: str, port: int) -> None:
        super().__init__(host, port)
        self.keys: list[bytes] = []

    async def get(self, key: bytes, default: Any = None) -> Any:
        self.keys.append(key)
        return await super().get(key, default)

    async def multi_get(self, *keys: bytes) -> Any:
        self.keys.extend(keys)
        return await super().multi_get(*keys)

    async def add(self, key: bytes, value: bytes, exptime: int = 0) -> Any:
        self.keys.append(key)
        return await super().add(key, value, exptime=exptime)

    async def set(self, key: bytes, value: bytes, exptime: int = 0) -> Any:
        self.keys.append(key)
        return await super().set(key, value, exptime=exptime)

    async def touch(self, key: bytes, exptime: int) -> Any:
        self.keys.append(key)
        return await super().touch(key, exptime)


class Server:
    def __init__(self, kind: ServerKind, client: Any) -> None:
        self.kind = kind
        self.client = client

    def cache(
        self,
        *,
        namespace: str | None = None,
        expiration_time: timedelta = EXPIRATION,
    ) -> Any:
        """A backend of this kind on the real client."""
        name = namespace or unique_namespace()
        match self.kind:
            case ServerKind.REDIS:
                from beanie.cache.redis import RedisCache

                return RedisCache(
                    self.client,
                    expiration_time=expiration_time,
                    namespace=name,
                )
            case ServerKind.VALKEY:
                from beanie.cache.valkey import ValkeyCache

                return ValkeyCache(
                    self.client,
                    expiration_time=expiration_time,
                    namespace=name,
                )
            case ServerKind.MEMCACHED:
                from beanie.cache.memcached import MemcachedCache

                return MemcachedCache(
                    self.client,
                    expiration_time=expiration_time,
                    namespace=name,
                )

    async def keys_of(self, cache: Any) -> list[bytes]:
        """The keys of the namespace of `cache` on the server (Memcached: the
        keys the client was given)."""
        namespace: str = cache.namespace
        if self.kind is ServerKind.MEMCACHED:
            return [
                k
                for k in dict.fromkeys(self.client.keys)
                if namespace.encode() in k
            ]
        found = [
            key async for key in self.client.scan_iter(match=f"*{namespace}*")
        ]
        return sorted(found)

    async def version_key(self, cache: Any) -> Any:
        """The key that holds the version of the scope of `cache`."""
        keys = [
            k
            for k in await self.keys_of(cache)
            if k.endswith(VERSION_SUFFIX.encode())
        ]
        assert keys, "the cache has not made a version key yet"
        return keys[-1]

    async def version_of(self, cache: Any) -> bytes | None:
        key = await self.version_key(cache)
        raw: bytes | None = await self.client.get(key)
        return raw

    async def delete(self, key: Any) -> None:
        await self.client.delete(key)

    async def close(self) -> None:
        if self.kind is ServerKind.MEMCACHED:
            await self.client.close()
        else:
            await self.client.aclose()


async def _connect(kind: ServerKind) -> Server:
    match kind:
        case ServerKind.REDIS:
            url = os.environ.get("REDIS_URL")
            if not url:
                unreachable(kind, "REDIS_URL is not set")
            from redis.asyncio import Redis

            client: Any = Redis.from_url(str(url))
            ping = client.ping
        case ServerKind.VALKEY:
            url = os.environ.get("VALKEY_URL")
            if not url:
                unreachable(kind, "VALKEY_URL is not set")
            from valkey.asyncio import Valkey

            client = Valkey.from_url(str(url))
            ping = client.ping
        case ServerKind.MEMCACHED:
            host = os.environ.get("MEMCACHED_HOST")
            port = os.environ.get("MEMCACHED_PORT")
            if not host or not port:
                unreachable(
                    kind, "MEMCACHED_HOST or MEMCACHED_PORT is not set"
                )
            client = RecordingMemcached(str(host), int(str(port)))
            ping = client.version
    server = Server(kind, client)
    try:
        await ping()
    except Exception as error:
        await server.close()
        unreachable(kind, f"not reachable ({type(error).__name__})")
    return server


@asynccontextmanager
async def open_server(kind: ServerKind) -> AsyncIterator[Server]:
    """A real client of the server of `kind`, closed at the end."""
    server = await _connect(kind)
    try:
        yield server
    finally:
        await server.close()

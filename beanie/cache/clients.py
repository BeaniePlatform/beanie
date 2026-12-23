"""
What the distributed cache backends need from a client library, as
protocols. `redis.asyncio.Redis` and `valkey.asyncio.Valkey` satisfy
`RespClient`; `aiomcache.Client` satisfies `MemcachedClient`; so does any
other client with the same methods, and a test double. The cache classes name
these protocols, not the classes of a library, so the library inside can
change without a change of the public signature.
"""

from collections.abc import Awaitable
from typing import Any, Protocol


class RespClient(Protocol):
    """An async client of a Redis protocol server (Redis, Valkey,
    Dragonfly). It must not decode the answers (`decode_responses` off)."""

    def get_connection_kwargs(self) -> dict[str, Any]: ...

    async def mget(self, keys: Any) -> Any: ...

    async def get(self, name: Any) -> Any: ...

    async def set(
        self,
        name: Any,
        value: Any,
        *,
        px: int | None = None,
        nx: bool = False,
    ) -> Any: ...

    async def pexpire(self, name: Any, time: Any) -> Any: ...

    async def aclose(self) -> Any: ...


class MemcachedClient(Protocol):
    """An async Memcached client with the methods of `aiomcache.Client`."""

    def multi_get(self, *keys: Any) -> Awaitable[Any]: ...

    def get(self, key: Any, default: Any = None) -> Awaitable[Any]: ...

    def add(
        self, key: Any, value: Any, exptime: int = 0
    ) -> Awaitable[Any]: ...

    def set(
        self, key: Any, value: Any, exptime: int = 0
    ) -> Awaitable[Any]: ...

    def touch(self, key: Any, exptime: int) -> Awaitable[Any]: ...

    def close(self) -> Awaitable[Any]: ...


__all__ = [
    "MemcachedClient",
    "RespClient",
]

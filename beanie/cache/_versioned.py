import uuid
from abc import ABC, abstractmethod
from datetime import timedelta
from typing import Any

from bson.codec_options import DEFAULT_CODEC_OPTIONS, CodecOptions

from beanie._odm.cache import CacheRead
from beanie.cache._codec import decode_value, encode_value
from beanie.cache._safe import SafeAccess
from beanie.exceptions import CacheBackendError, CacheError


def _check_client(client: Any, protocol: type, *, example: str) -> None:
    """Refuse a cache client that lacks any required method of `protocol`,
    naming the missing methods with a hint."""
    required = tuple(
        name
        for name, value in vars(protocol).items()
        if callable(value) and not name.startswith("_")
    )
    missing = [
        name for name in required if not callable(getattr(client, name, None))
    ]
    if missing:
        raise CacheError(
            f"{type(client).__name__} is not a {protocol.__name__}: "
            f"missing {', '.join(missing)}",
            hint=(
                f"Pass an object implementing {protocol.__name__}, "
                f"for example {example}."
            ),
        )


class VersionedCache(ABC):
    """
    The shared part of the network cache backends: a version token per scope
    that every entry carries, and the get, set and invalidate that use it.

    An entry is a hit only when the version it was stored under is the
    current one. If the server drops the version key (eviction), a new token
    is made and every older entry becomes a miss, never a stale hit. A
    subclass gives only the calls of its client: the keys, the read of an
    entry with its version, the write of an entry and the write of a
    version.
    """

    expiration_time: timedelta

    def __init__(self, expiration_time: timedelta):
        if expiration_time <= timedelta(0):
            raise CacheError(
                "expiration_time must be positive",
                hint="Pass a positive timedelta, for example expiration_time=timedelta(seconds=60).",
            )
        self.expiration_time = expiration_time
        self._safe = SafeAccess(type(self).__name__)
        self._codecs: dict[str, CodecOptions[Any]] = {}

    def bind_codec_options(
        self, scope: str, options: CodecOptions[Any]
    ) -> None:
        """Beanie calls this every time a scope is used: the BSON options of the
        collection the scope comes from."""
        self._codecs[scope] = options

    def _codec(self, scope: str) -> CodecOptions[Any]:
        codec = self._codecs.get(scope)
        return codec if codec is not None else DEFAULT_CODEC_OPTIONS

    @abstractmethod
    async def _read_pair(
        self, scope: str, key: str
    ) -> tuple[bytes | None, bytes | None]:
        """The raw entry and the raw version of the scope, in one request."""

    @abstractmethod
    async def _add_version(self, scope: str, token: str) -> bytes | None:
        """Store `token` as the version of the scope only if there is none,
        and give the version that the server holds now (None if gone)."""

    @abstractmethod
    async def _write_entry(self, scope: str, key: str, raw: bytes) -> None:
        """Store an entry with the lifetime of an entry."""

    @abstractmethod
    async def _write_version(self, scope: str, token: str) -> None:
        """Store `token` as the version of the scope, with the lifetime of a
        version."""

    async def _current_version(self, scope: str, found: bytes | None) -> str:
        if found is not None:
            return found.decode("ascii")
        # Two processes may both get here; the one that stores first wins.
        stored = await self._add_version(scope, uuid.uuid4().hex)
        if stored is None:
            raise CacheBackendError(
                "the version key is gone right after add",
                hint="Look at the cache server: the key may have been evicted at once (memory too small) or the write was lost.",
            )
        return stored.decode("ascii")

    async def get(self, scope: str, key: str) -> CacheRead:
        async def read() -> CacheRead:
            raw, found = await self._read_pair(scope, key)
            version = await self._current_version(scope, found)
            if raw is None:
                return CacheRead(None, version)
            try:
                value, stored = decode_value(raw, self._codec(scope))
            except Exception as error:
                self._safe.failed("decode", error)
                return CacheRead(None, version)
            if stored != version:
                return CacheRead(None, version)
            return CacheRead(value, version)

        return await self._safe.get(read)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        async def write() -> bool:
            if version is None:
                return False
            raw = encode_value(value, version, self._codec(scope))
            if raw is None:
                return False
            # An error here, typically "object too large for cache", must
            # not fail the query the cache is accelerating.
            await self._write_entry(scope, key, raw)
            return True

        await self._safe.set(write)

    async def invalidate(self, scope: str) -> None:
        await self._write_version(scope, uuid.uuid4().hex)
        self._safe.reset()

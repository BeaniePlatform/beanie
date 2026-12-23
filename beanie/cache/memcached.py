import hashlib
import math
import re
from datetime import timedelta

from beanie.cache._codec import KeyPart
from beanie.cache._versioned import VersionedCache, _check_client
from beanie.cache.clients import MemcachedClient
from beanie.exceptions import CacheError

# Memcached treats larger relative expirations as absolute unix timestamps.
_MAX_RELATIVE_TTL = timedelta(days=30)
_MAX_KEY_BYTES = 250
# A key is the namespace, a 16 char hash of the scope (the collection name),
# and a Beanie key of 64 hex chars (see LRUCache.create_key); the longest
# suffix, ':version', is shorter than that.
_SCOPE_BYTES = 16
_BEANIE_KEY_BYTES = 64 + 1 + _SCOPE_BYTES
_NAMESPACE_PATTERN = re.compile(r"[\x21-\x7e]+")


class MemcachedCache(VersionedCache):
    """
    Query cache stored in Memcached, using ``aiomcache``.

    ```python
    from aiomcache import Client

    class Product(Document):
        class Settings:
            use_cache = True
            cache_backend = MemcachedCache(
                Client("localhost", 11211), namespace="shop-product"
            )
    ```

    Expiration is whole seconds, at most 30 days. Memcached manages its
    own LRU eviction, so ``Settings.cache_capacity`` has no effect. A
    result larger than the server's item limit (1 MB by default) is simply
    not cached.
    """

    def __init__(
        self,
        client: MemcachedClient,
        *,
        expiration_time: timedelta = timedelta(minutes=10),
        namespace: str = "beanie",
    ):
        super().__init__(expiration_time)
        if expiration_time > _MAX_RELATIVE_TTL:
            raise CacheError(
                "expiration_time must be at most 30 days",
                hint="Pass a timedelta of 1 to 2592000 seconds, for example expiration_time=timedelta(seconds=60).",
            )
        max_namespace = _MAX_KEY_BYTES - _BEANIE_KEY_BYTES - 1
        if (
            not _NAMESPACE_PATTERN.fullmatch(namespace)
            or len(namespace) > max_namespace
        ):
            raise CacheError(
                "namespace must be printable ASCII without whitespace and "
                f"at most {max_namespace} characters",
                hint="Use letters, digits and punctuation only, for example namespace='shop'.",
            )
        _check_client(
            client,
            MemcachedClient,
            example='aiomcache.Client("localhost", 11211)',
        )
        self.client = client
        self.namespace = namespace

    @staticmethod
    def _scope_part(scope: str) -> str:
        # A collection name may hold characters a Memcached key cannot.
        return hashlib.sha256(scope.encode()).hexdigest()[:_SCOPE_BYTES]

    def _key(self, scope: str, key: str) -> bytes:
        part = self._scope_part(scope)
        return f"{self.namespace}:{part}:{key}".encode("ascii")

    def _version_key(self, scope: str) -> bytes:
        part = self._scope_part(scope)
        return f"{self.namespace}:{part}:{KeyPart.VERSION}".encode("ascii")

    def _version_seconds(self) -> int:
        """The lifetime of a version key: twice that of an entry, at most the
        longest relative time of Memcached."""
        seconds = math.ceil(self.expiration_time.total_seconds() * 2)
        return min(seconds, int(_MAX_RELATIVE_TTL.total_seconds()))

    async def _read_pair(
        self, scope: str, key: str
    ) -> tuple[bytes | None, bytes | None]:
        raw, found = await self.client.multi_get(
            self._key(scope, key), self._version_key(scope)
        )
        return raw, found

    async def _add_version(self, scope: str, token: str) -> bytes | None:
        version_key = self._version_key(scope)
        # add() stores only when the key is missing, so two processes agree.
        await self.client.add(
            version_key,
            token.encode("ascii"),
            exptime=self._version_seconds(),
        )
        return await self.client.get(version_key)

    async def _write_entry(self, scope: str, key: str, raw: bytes) -> None:
        await self.client.set(
            self._key(scope, key),
            raw,
            exptime=math.ceil(self.expiration_time.total_seconds()),
        )
        # the version must outlive the entry that was stored under it
        await self.client.touch(
            self._version_key(scope), self._version_seconds()
        )

    async def _write_version(self, scope: str, token: str) -> None:
        await self.client.set(
            self._version_key(scope),
            token.encode("ascii"),
            exptime=self._version_seconds(),
        )

    async def close(self) -> None:
        """Close the underlying client connections."""
        await self.client.close()


__all__ = [
    "MemcachedCache",
]

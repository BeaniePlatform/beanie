import re
from datetime import timedelta

from beanie.cache._codec import KeyPart
from beanie.cache._versioned import VersionedCache, _check_client
from beanie.cache.clients import RespClient
from beanie.exceptions import CacheError

_NAMESPACE_PATTERN = re.compile(r"[^\s{}]+")


class RespCache(VersionedCache):
    """
    Shared implementation for RESP-protocol servers (Redis, Valkey).

    Entries are stored as BSON under ``{namespace:scope}:key`` with a
    per-entry TTL, so ``Settings.cache_expiration_time`` has no effect on
    this backend - pass ``expiration_time`` here. ``cache_capacity`` has no
    meaning either: eviction is the server's ``maxmemory-policy``.

    The braces are a Redis Cluster hash tag: the entry key and the version
    key of a scope are in one slot, so the one read of both works on a
    cluster. The version of a scope is a random token under
    ``{namespace:scope}:version``, which lives twice as long as an entry (an
    entry cannot outlive its version, so a missing version is a miss and
    never a stale hit). An entry carries the
    version it was stored under and counts as a miss when the scope has a
    newer one. If the server drops the version key (eviction), a new token
    is made and every older entry becomes a miss, never a stale hit.
    """

    def __init__(
        self,
        client: RespClient,
        *,
        expiration_time: timedelta = timedelta(minutes=10),
        namespace: str = "beanie:cache",
    ):
        super().__init__(expiration_time)
        if not _NAMESPACE_PATTERN.fullmatch(namespace):
            raise CacheError(
                "namespace must not be empty and must not hold braces or "
                "whitespace",
                hint="Braces are the hash tag of Redis Cluster; use a name "
                "such as 'shop:product'.",
            )
        _check_client(
            client,
            RespClient,
            example="Redis.from_url(url) or Valkey.from_url(url)",
        )
        if client.get_connection_kwargs().get("decode_responses"):
            raise CacheError(
                "the client decodes the answers (decode_responses=True), "
                "but the cache stores BSON bytes",
                hint="Create the client without decode_responses, for "
                "example Redis.from_url(url).",
            )
        self.client = client
        self.namespace = namespace

    def _key(self, scope: str, key: str) -> str:
        return f"{{{self.namespace}:{scope}}}:{key}"

    def _version_key(self, scope: str) -> str:
        return f"{{{self.namespace}:{scope}}}:{KeyPart.VERSION}"

    def _version_ms(self) -> int:
        """The lifetime of a version key: twice that of an entry."""
        return max(1, int(self.expiration_time.total_seconds() * 2000))

    async def _read_pair(
        self, scope: str, key: str
    ) -> tuple[bytes | None, bytes | None]:
        raw, found = await self.client.mget(
            [self._key(scope, key), self._version_key(scope)]
        )
        return raw, found

    async def _add_version(self, scope: str, token: str) -> bytes | None:
        version_key = self._version_key(scope)
        await self.client.set(
            version_key, token, nx=True, px=self._version_ms()
        )
        return await self.client.get(version_key)

    async def _write_entry(self, scope: str, key: str, raw: bytes) -> None:
        await self.client.set(
            self._key(scope, key),
            raw,
            px=max(1, int(self.expiration_time.total_seconds() * 1000)),
        )
        # the version must outlive the entry that was stored under it
        await self.client.pexpire(self._version_key(scope), self._version_ms())

    async def _write_version(self, scope: str, token: str) -> None:
        await self.client.set(
            self._version_key(scope), token, px=self._version_ms()
        )

    async def close(self) -> None:
        """Close the underlying client connection pool."""
        await self.client.aclose()

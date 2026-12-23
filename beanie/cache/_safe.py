import logging
from collections.abc import Awaitable, Callable

from beanie._odm.cache import CacheRead

logger = logging.getLogger(__name__.rsplit(".", 1)[0])

# What became of the call whose action failed: one text for each case.
_CONSEQUENCE = {
    "get": "treated as a cache miss",
    "decode": "treated as a cache miss",
    "set": "the result is not cached",
}


class SafeAccess:
    """
    Runs the get and set of one cache backend so that a server outage or a
    corrupt entry cannot fail the query the cache belongs to.

    Any server or codec error (connection lost, timeout, an entry that is not
    valid BSON or not one of ours, a value that cannot be encoded) counts as a
    miss for get and as "not cached" for set. Programming errors
    (`AttributeError`) are never swallowed. The first error of a backend is
    logged at warning level; later ones at debug level, so a server that stays
    down does not flood the log, until a call reaches the server and works
    again: the next failure is a warning again. A call that is skipped without
    asking the server (a store with no version) does not count as working.
    """

    def __init__(self, backend: str):
        self.backend = backend
        self._warned = False

    def reset(self) -> None:
        self._warned = False

    def failed(self, action: str, error: Exception) -> None:
        level = logging.DEBUG if self._warned else logging.WARNING
        self._warned = True
        logger.log(
            level,
            "%s cache %s failed, %s: %s: %s",
            self.backend,
            action,
            _CONSEQUENCE[action],
            type(error).__name__,
            error,
        )

    async def get(self, read: Callable[[], Awaitable[CacheRead]]) -> CacheRead:
        try:
            found = await read()
            self._warned = False
            return found
        except AttributeError:
            raise
        except Exception as error:
            self.failed("get", error)
            # No version: a later set of this query is skipped, it would
            # have nothing to compare with.
            return CacheRead(None, None)

    async def set(self, write: Callable[[], Awaitable[bool]]) -> None:
        """`write` gives True when it asked the server, False when it skipped
        the store: only an answer of the server ends an outage."""
        try:
            if await write():
                self._warned = False
        except AttributeError:
            raise
        except Exception as error:
            self.failed("set", error)

from beanie.cache._resp import RespCache


class ValkeyCache(RespCache):
    """
    Query cache stored in Valkey, using the ``valkey`` client library.

    Behaves exactly like `RedisCache` (same storage format, TTL and
    namespace rules); it exists so deployments that exclude the ``redis``
    package can use Beanie's cache without it.
    """


__all__ = [
    "ValkeyCache",
]

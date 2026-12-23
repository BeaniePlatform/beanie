from beanie.cache._resp import RespCache


class RedisCache(RespCache):
    """
    Query cache stored in Redis.

    ```python
    from redis.asyncio import Redis

    class Product(Document):
        class Settings:
            use_cache = True
            cache_backend = RedisCache(
                Redis.from_url("redis://localhost"),
                expiration_time=timedelta(minutes=5),
                namespace="shop:product",
            )
    ```

    Use a distinct ``namespace`` per model when several share one Redis,
    and create the client without ``decode_responses`` (the default). The
    same class works unchanged against Dragonfly and other
    Redis-protocol servers; for Valkey see `ValkeyCache`.
    """


__all__ = [
    "RedisCache",
]

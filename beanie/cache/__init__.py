"""
The protocol of a query-cache backend (`CacheBackend`), the default backend
(`LRUCache`) and the distributed backends.

Each backend lives in its own module so importing one never requires the
client libraries of the others:

- `beanie.cache.redis.RedisCache` (`pip install beanie[cache-redis]`)
- `beanie.cache.valkey.ValkeyCache` (`pip install beanie[cache-valkey]`)
- `beanie.cache.memcached.MemcachedCache`
  (`pip install beanie[cache-memcached]`)
"""

from beanie._moved import publish
from beanie._odm.cache import CacheBackend, CacheRead, LRUCache

__all__ = ["CacheBackend", "CacheRead", "LRUCache"]

publish(__name__, __all__)

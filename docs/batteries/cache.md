# Distributed cache

The built-in [query cache](../odm/cache.md) lives in the memory of one process. Every worker and replica of your application has its own copy, and a restart empties it. A distributed cache keeps the results on a cache server. All instances of your application then share it, and it survives restarts.

Beanie has backends for three servers. Each has its own extra, so you install only the client you use.

| Server | Class | Install |
|---|---|---|
| Redis (and Dragonfly, and other servers that speak the Redis protocol) | `beanie.cache.redis.RedisCache` | `pip install "beanie[cache-redis]"` |
| Valkey | `beanie.cache.valkey.ValkeyCache` | `pip install "beanie[cache-valkey]"` |
| Memcached | `beanie.cache.memcached.MemcachedCache` | `pip install "beanie[cache-memcached]"` |

## Use a backend

Set `use_cache = True` and give the backend as `cache_backend`.

### Redis

```python
from datetime import timedelta

from redis.asyncio import Redis

from beanie import Document, DocumentConfig
from beanie.cache.redis import RedisCache


class Product(Document):
    name: str
    price: float

    beanie_config = DocumentConfig(
        use_cache=True,
        cache_backend=RedisCache(
            Redis.from_url("redis://localhost:6379"),
            expiration_time=timedelta(minutes=5),
            namespace="shop:product",
        ),
    )
```

Create the Redis client without `decode_responses`. That is the default; a client with `decode_responses=True` is refused with a `CacheError` when the cache is made.

The cache classes take a protocol, not a class of a library: the clients of `RedisCache` and `ValkeyCache` (Redis, Valkey, Dragonfly) must satisfy `beanie.cache.clients.RespClient`, and a Memcached client `beanie.cache.clients.MemcachedClient`. `redis.asyncio.Redis`, `valkey.asyncio.Valkey` and `aiomcache.Client` do, and so does any other client with the same methods, for example a test double. Beanie validates the client when the cache is constructed and raises `CacheError` (naming the missing required methods, with a hint) if any protocol method is missing or not callable. At run time, `AttributeError` is not swallowed as a cache miss.

## Client protocols and custom keys

Custom client or backend authors need these members:

- `beanie.cache.clients.RespClient`: `get_connection_kwargs`, `mget`, `get`, `set`, `pexpire`, `aclose`.
- `beanie.cache.clients.MemcachedClient`: `multi_get`, `get`, `add`, `set`, `touch`, `close`.
- `beanie.cache.LRUCache.create_key(*args)`: hashes query arguments into a fixed-length 64-character ASCII hex key safe for network backends.

### Valkey

`ValkeyCache` works the same way, with the `valkey` library:

```python
from valkey.asyncio import Valkey

from beanie.cache.valkey import ValkeyCache


class Product(Document):
    name: str

    beanie_config = DocumentConfig(
        use_cache=True,
        cache_backend=ValkeyCache(
            Valkey.from_url("redis://localhost:6379"),
            expiration_time=timedelta(minutes=5),
            namespace="shop:product",
        ),
    )
```

### Memcached

```python
from aiomcache import Client

from beanie.cache.memcached import MemcachedCache


class Product(Document):
    name: str

    beanie_config = DocumentConfig(
        use_cache=True,
        cache_backend=MemcachedCache(
            Client("localhost", 11211),
            expiration_time=timedelta(minutes=5),
            namespace="shop-product",
        ),
    )
```

## What the cache does

It works as the [query cache](../odm/cache.md). The first run of a query goes to MongoDB and stores the result on the server. The same query from any instance returns the stored result, until it expires.

```python
products = await Product.find(
    Product.name == "Milka"
).to_list()  # from MongoDB, stored
products = await Product.find(
    Product.name == "Milka"
).to_list()  # from the cache server
```

A write through Beanie clears the cached results of the model on the server, for all instances of your application. The cache does not see changes made by other programs or inside a transaction before the commit: call `await Product.clear_cache()` after them. Use `ignore_cache=True` on a query to read fresh data. See [Query cache](../odm/cache.md) for what the cache sees and when it pays.

## Options

| Option | Meaning |
|---|---|
| `expiration_time` | How long a result stays valid. Default 10 minutes. |
| `namespace` | A prefix for the keys. Use a different one for each model when models share a server. Default `beanie:cache` for Redis and Valkey, `beanie` for Memcached. For Redis and Valkey it must not be empty and must not hold braces or whitespace. |

The settings `cache_expiration_time` and `cache_capacity` of the model do not apply to these backends. Set the time here. The server decides what to remove when it is full, with its own policy, for example `maxmemory-policy` in Redis.

## What is stored

Each cached result is stored as BSON alongside a per-collection version token:

| Backend | Result key | Version key | Version TTL |
| --- | --- | --- | --- |
| Redis / Valkey | `{<namespace>:<database>.<collection>}:<query_hash>` | `{<namespace>:<database>.<collection>}:version` | `2 x expiration_time` |
| Memcached | `<namespace>:<scope_hash>:<query_hash>` | `<namespace>:<scope_hash>:version` | `2 x expiration_time` (capped at 30 days) |

- **Cluster slots & scope hash**: On Redis/Valkey, the `{...}` hash tag places a collection's results and version key in the same Redis Cluster slot (verified on key slots, not on a live cluster). On Memcached, `<scope_hash>` is the first 16 characters of a SHA-256 of the database and collection name, and 30 days is Memcached's maximum relative TTL.
- **Version invalidation**: Each version key holds a random value that never outlives its results; reading a version does not renew it, while storing an entry does. A write through Beanie sets a new version (logging a warning if the version write fails), immediately invalidating older entries. If eviction (such as `maxmemory`) drops the version key, a new one is generated and older entries are ignored.
- **Safe BSON serialization**: Beanie never uses `pickle`, so a compromised cache server cannot execute arbitrary code in your application. Only plain-document results are cached, encoded and decoded with the model client's BSON options (such as `tz_aware=True`) so cache hits match MongoDB exactly - even when models with different client options share one backend.

## Limits

- Memcached counts the expiration in whole seconds, with a maximum of 30 days. A result larger than the item limit of the server (1 MB by default) is not cached, and the query still works. A namespace for Memcached is printable ASCII without spaces, at most 168 characters (a Memcached key is at most 250 bytes: the namespace, the 16 characters of the scope hash and the 64 characters of the key of the query make up the rest).
- A zero or negative `expiration_time` raises `CacheError`, which is a `ValueError`.
- Call `await backend.close()` when your application stops to close the connections. Beanie does not close it for you: you created the client, so you own it (`init_beanie` and document teardown never close a cache client).
- A cache never fails a query or a MongoDB write. If the server is down, times out, or an entry cannot be read (not valid BSON, or not written by Beanie), the read counts as a cache miss and the query goes to MongoDB. A write to the cache that fails is skipped, and an automatic clearing after a MongoDB write logs a warning while the write still succeeds (old results stay until they expire). An explicit `clear_cache()` always raises `CacheBackendError` when the server is unreachable or fails. The first error of a backend is logged at warning level by the logger `beanie.cache`; the next ones at debug level.

## Security

The cache server is part of the trusted database tier. What sits under a key is returned to your application as the rows MongoDB gave (checked by the model only), so whoever can write to the cache server can change what your application reads. Treat it like the database:

- Use TLS and a login, and keep the server on a private network.
- Limit the namespace with an ACL, and never share the server with something less trusted.
- Think twice before you cache models that decide rights (roles, tokens, users).

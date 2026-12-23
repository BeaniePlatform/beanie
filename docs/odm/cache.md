# Query cache

The query cache keeps the result of a query in memory. When the same query runs again, Beanie returns the stored result and does not ask the database. It is useful for data that is read often and changes rarely, such as a list of countries.

## Turn it on

Set `use_cache = True` in `Settings`.

```python
from datetime import timedelta

from beanie import Document, DocumentConfig


class Country(Document):
    code: str
    name: str
    population: int = 0

    beanie_config = DocumentConfig(
        use_cache=True,
        cache_capacity=100,
        cache_expiration_time=timedelta(hours=1),
    )
```

| Setting | Default | Meaning |
|---|---|---|
| `use_cache` | `False` | Turn the cache on for this class. |
| `cache_capacity` | `32` | How many query results to keep. When the cache is full, the result used least recently is dropped. A result that a write made stale stays and counts until it is read again or is the least recently used, so a still valid result can be dropped before it. |
| `cache_expiration_time` | 10 minutes | How long a result stays valid. After that, the query goes to the database again. |
| `cache_backend` | none | Where to store the results. By default, in the memory of the process. |

Each document class has its own cache. A class without `use_cache` never uses a cache.

## How it works

The first run of a query asks the database and stores the result. The same query again returns the stored result.

```python
countries = await Country.find(Country.code == "CR").to_list()   # database
countries = await Country.find(Country.code == "CR").to_list()   # cache
```

The cache key is built from the query, so a query with other criteria, sort or limit is a different entry.

These calls use the cache: `find(...).to_list()` (also with `fetch_links=True`), `find_one()`, `get()`, `first_or_none()`, `find_all()`, `aggregate(...).to_list()` and the aggregation methods `sum()`, `avg()`, `min()` and `max()`. Iterating a query with `async for` does not use it: it reads the result in batches and never holds all of it, and a cache would have to. A call with a length, `to_list(10)`, neither reads nor writes the cache.

## A write through Beanie clears the cache

When you write through Beanie, all cached results of that model are dropped. The next read goes to the database and stores a fresh result.

```python
country = await Country.find_one(Country.code == "CR")  # database, stored
country.name = "Costa Rica"
await country.save()  # the cache of Country is cleared

await Country.find_one(Country.code == "CR")  # database again, the new name
```

This holds for every write: `insert`, `save`, `replace`, `set`, `inc`, `update`, `delete`, `insert_many`, `replace_many`, `update_all`, `delete_all`, the same on a query (`find(...).update(...)`, `find(...).delete()`, `upsert`), and a `BulkWriter`.

Beanie drops all results of the model, also those of queries the write did not touch. It cannot tell which queries a write changes, and an extra trip to the database is cheaper than a wrong answer. So a model that is written often gets little from the cache.

A view is cleared when its source is written, and also when a collection its pipeline reads with `$lookup`, `$graphLookup` or `$unionWith` is written.

A model that has links is cleared when the collection of a linked class is written, also when the link is inside a list, is a back link, or is a link of a linked class (a read with `fetch_links=True` holds the linked documents). There is nothing to declare: the links of the model say it.

The clearing runs after the write. When a cache backend (built-in server cache or custom backend) fails while it is cleared, the write is already done and stays: the call returns normally and a warning goes to the log (`beanie._odm.cache`), the same for every backend. Cached results of the model may be stale until the backend works again; call `clear_cache()`, which raises a `CacheBackendError` (the error of the backend is its `__cause__`) when the backend still fails. The error of a backend never turns a successful write into a failed one. When the write itself failed, its own error is the one you get, with a note about the cache.

## Reads in a transaction

A read that gets a `session` does not use the cache. It does not take a result from it and does not store one.

```python
async with await session.start_transaction():
    await country.set({Country.name: "Costa Rica"}, session=session)
    c = await Country.find_one(
        Country.code == "CR", session=session
    )  # the database, sees the new name
```

A transaction sees its own changes that are not committed yet, and the cache does not. What the transaction reads must not reach other readers either, because the transaction can still be rolled back. So every read with a session goes to the database. It holds for `find()`, `find_one()`, `get()`, `aggregate()` and the aggregation methods. See [Transactions](transactions.md).

## What the cache does not see

- **Changes made by other programs**: a script, `mongosh`, another service.
- **Changes made in a transaction**: Beanie clears the cache when the write call returns, before the commit. Another process can read the old data in between and store it.
- **Writes in another process, when the cache is the default one.** The default cache lives in the memory of one process, and a write clears only that process. For several workers use a [cache server](../batteries/cache.md), which all of them share.

For these cases clear the cache yourself, after the change:

```python
async with await session.start_transaction():
    await country.save(session=session)
await Country.clear_cache()      # after the commit
```

`clear_cache()` makes every cached result of the model stale, also those stored by other processes in a cache server. It does nothing for a model without the cache. It is cheap: one write to the cache, nothing is scanned. The default cache does not delete the old results either: the model gets a new version, so an old result is never returned, and it is dropped when it is read again or when it is the least recently used one and the cache needs room for another. Until then it counts against `cache_capacity`.

If automatic clearing after a write fails (the cache server is down), the write still succeeds and old results stay until they expire. An explicit `clear_cache()` always raises `CacheBackendError` when clearing fails (for Redis, Valkey, Memcached, and custom backends alike).

## Use the cache right

The cache pays when a query is slow or the database is far, and the data changes rarely. Measured with MongoDB on the same machine and with MongoDB 20 ms away (median, milliseconds):

| Call | MongoDB near | Default cache | Redis, near | MongoDB 20 ms away | Default cache | Redis |
|---|---|---|---|---|---|---|
| `find_one` | 1.0 | 0.04 | 0.6 | 22 | 0.03 | 1.3 |
| `find` of 100 documents | 1.7 | 0.43 | 1.2 | 23 | 0.42 | 1.9 |
| `aggregate` over 20000 documents | 8.9 | 0.02 | 0.6 | 30 | 0.02 | 1.4 |

- **Good fit:** reference data (countries, categories, settings), heavy aggregations for a dashboard, any read of a database that is far away.
- **Poor fit:** data that changes all the time (every write clears the cache of the model), and a simple lookup in a database on the same machine, where a cache server is not faster than MongoDB itself.
- **Keep `cache_expiration_time` short for data that other programs change.** It is the longest time a result can be old.
- **Pass `ignore_cache=True` where the answer must be current**, for example the check before a payment.
- **Call `clear_cache()`** after a transaction, a migration or a change made outside Beanie.

## What you get is yours

A result from the cache is a new object each time. You can change a document, a list or a nested value you got, on the first read and on later ones, and the cache keeps the original.

```python
countries = await Country.find().to_list()
countries[0].name = "changed"          # does not touch the cache

again = await Country.find().to_list()
again[0].name                          # the stored name
```

The default cache keeps a result as BSON and decodes it on every read. For 1000 documents that costs about 1 ms more than handing out the stored objects.

## Skip the cache

Pass `ignore_cache=True` to get fresh data from the database for one call:

```python
country = await Country.find_one(Country.code == "CR", ignore_cache=True)
countries = await Country.find(ignore_cache=True).to_list()
total = await Country.find().sum(Country.population, ignore_cache=True)
```

## Another place for the cache

The default cache lives in one process. Each worker or replica of your application has its own, and a restart empties it. To share the cache between processes, use a cache server. See [Distributed cache](../batteries/cache.md).

You can also write your own backend. It is a subclass of `CacheBackend` with three async methods. A scope is the name of the database and of the collection, for example `shop.products` (see [Several databases](multiple-databases.md)):

- `get(scope, key)` returns `CacheRead(value, version)`: the stored result, or `None`, and the current version of the scope.
- `set(scope, key, value, version)` stores a result under the version `get` gave. The query read that version before it went to MongoDB, so a slow query that started before a write cannot store its old result as a new one.
- `invalidate(scope)` gives the scope a new version that was never used before. A result stored under an older version must not be returned any more.

`CacheBackend` also has two optional members with a default that does nothing:

- `bind_codec_options(scope, options)` gives the BSON options of the client a scope comes from (time zones, UUID representation). Override it if your backend stores BSON: encode and decode the scope with these options, so that a hit equals a miss. Beanie calls it every time a scope is used.
- `close()` releases what the backend holds, for example a connection pool. Beanie does not call it: the owner of the client does.

An object that lacks any of the five members is refused when `init_beanie` runs, with a `CacheError` that names the missing ones. A class that has all five members is accepted without a base class, but subclassing `CacheBackend` gives you the two defaults. The default cache, `LRUCache`, is in `beanie.cache`.

A backend must not hand out the objects it keeps: the caller may change what it gets. Copy on `set` and on `get`, as the default cache (it keeps BSON) and the cache servers do.

```python
import copy
import uuid
from typing import Any

from beanie import Document
from beanie.cache import CacheBackend, CacheRead


class DictCache(CacheBackend):
    def __init__(self):
        self.data = {}
        self.versions = {}

    async def get(self, scope: str, key: str) -> CacheRead:
        version = self.versions.get(scope, "0")
        stored = self.data.get((scope, key))
        if stored is None or stored[0] != version:
            return CacheRead(None, version)
        return CacheRead(copy.deepcopy(stored[1]), version)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        self.data[(scope, key)] = (version, copy.deepcopy(value))

    async def invalidate(self, scope: str) -> None:
        self.versions[scope] = uuid.uuid4().hex


class Country(Document):
    code: str

    beanie_config = DocumentConfig(
        use_cache=True,
        cache_backend=DictCache(),
    )
```

`cache_capacity` and `cache_expiration_time` apply to the built-in cache only. A custom backend decides this itself.

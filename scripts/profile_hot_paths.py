"""CPU time against wall time of common Beanie operations on small documents.

Wall time includes waiting for MongoDB; CPU time (process_time) is what this
Python process spends working. The share of CPU in the wall time shows which
operations are worth speeding up on the Python side at all. Needs a MongoDB
(BEANIE_BENCH_DSN, default mongodb://localhost:27017), uses a database
with a new name on every run (profile_hot_<hex>) and drops it at the end.

    python scripts/profile_hot_paths.py
"""

import asyncio
import os
import statistics
import time
from collections.abc import Awaitable, Callable

from bench_database import unique_database_name
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie.fields import Link

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
SINGLE = 400
BATCH = 200
MIN_SAMPLE_SECONDS = 1.0


class Owner(Document):
    name: str = "owner"

    class Settings:
        name = "owners"


class Item(Document):
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"
    e: int = 5
    f: str = "f"
    g: int = 7
    h: str = "h"
    owner: Link[Owner] | None = None

    class Settings:
        name = "items"


class Tracked(Document):
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"

    class Settings:
        name = "tracked"
        use_state_management = True
        use_revision = True


async def measure(
    label: str, fn: Callable[[], Awaitable[object]], per: int, repeat: int = 3
) -> None:
    """process_time ticks coarsely on Windows (about 15 ms), so each sample
    repeats the operation until at least a second of wall time has passed."""
    walls, cpus = [], []
    for _ in range(repeat):
        runs = 0
        wall0, cpu0 = time.perf_counter(), time.process_time()
        while time.perf_counter() - wall0 < MIN_SAMPLE_SECONDS:
            await fn()
            runs += 1
        walls.append((time.perf_counter() - wall0) / (runs * per))
        cpus.append((time.process_time() - cpu0) / (runs * per))
    wall = statistics.median(walls) * 1e6
    cpu = statistics.median(cpus) * 1e6
    share = cpu / wall * 100
    print(
        f"{label:34s} wall {wall:8.1f} us   cpu {cpu:8.1f} us   {share:5.0f}%"
    )


async def main() -> None:
    client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("profile_hot")
    try:
        await init_beanie(
            database=client[database_name],
            document_models=[Owner, Item, Tracked],
        )
        owner = Owner()
        await owner.insert()
        link = Link(owner.to_ref(), Owner)
        items = [Item(owner=link) for _ in range(BATCH)]
        await Item.insert_many(items)
        stored = await Item.find_all().to_list()
        ids = [doc.id for doc in stored]
        tracked = Tracked()
        await tracked.insert()

        async def get_each() -> None:
            for i in range(SINGLE):
                await Item.get(ids[i % BATCH])

        async def find_one_each() -> None:
            for _ in range(SINGLE):
                await Item.find_one(Item.a == 1)

        async def insert_each() -> None:
            for _ in range(SINGLE):
                await Item().insert()

        async def save_each() -> None:
            for i in range(SINGLE):
                tracked.a = i
                await tracked.save()

        async def save_changes_each() -> None:
            for i in range(SINGLE):
                tracked.a = i + 1
                await tracked.save_changes()

        async def insert_many_batch() -> None:
            await Item.insert_many([Item() for _ in range(BATCH)])

        async def find_many_batch() -> None:
            await Item.find_all().to_list()

        async def find_links_batch() -> None:
            await Item.find(fetch_links=True).to_list()

        await measure("get by id", get_each, SINGLE)
        await measure("find_one", find_one_each, SINGLE)
        await measure("insert", insert_each, SINGLE)
        await measure("save (state mgmt + revision)", save_each, SINGLE)
        await measure("save_changes (state mgmt)", save_changes_each, SINGLE)
        await measure("insert_many", insert_many_batch, BATCH)
        await measure(
            "find_many to_list",
            find_many_batch,
            len(await Item.find_all().to_list()),
        )
        await measure(
            "find with fetch_links",
            find_links_batch,
            len(await Item.find_all().to_list()),
        )

    finally:
        await client.drop_database(database_name)
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())

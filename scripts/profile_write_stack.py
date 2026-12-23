"""Where the time of a write goes, layer by layer.

For insert_many, insert, replace, save and save_changes, with and without
use_state_management, the end to end time of N documents is split into:

  encode    Encoder.dump, the Document to the dict that goes to the driver
  snapshot  the state snapshot taken after the write (tracked classes only)
  diff      beanie_state.changes() (save_changes only)
  bson      the driver encoding that dict to BSON (pymongo C extension)
  wire      network, server and the async driver around it
  rest      everything else: hooks and actions, validate_on_save, query
            objects, id handling, the awaits between the layers

The first four and the bson layer are measured on their own with the
collector switched off; wire is the driver call on an already encoded dict
minus bson; rest is what remains of the end to end time. So the layers add
up to the end to end number by construction, and "rest" shows how much is
Beanie's own plumbing around the measured pieces.

Needs a MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017),
a database with a new name on every run (profile_write_<hex>), dropped at
the end. BEANIE_BENCH_DOCS sets N
(default 2000, the single operations are one round trip per document).

    python scripts/profile_write_stack.py
"""

import asyncio
import datetime
import decimal
import gc
import os
import statistics
import time
from collections.abc import Awaitable, Callable
from typing import Any

import bson
from bench_database import unique_database_name
from pydantic import BaseModel
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie._odm.utils.encoder import Encoder
from beanie.fields import DecimalAnnotation, Link

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
DOCS = int(os.environ.get("BEANIE_BENCH_DOCS", "2000"))
ROUNDS = 5


class Owner(Document):
    name: str = "owner"

    class Settings:
        name = "wstack_owners"


class Address(BaseModel):
    city: str
    zip: str


class Product(Document):
    name: str
    price: DecimalAnnotation
    quantity: int
    ratio: float
    active: bool
    tags: list[str]
    created: datetime.datetime
    address: Address
    notes: str | None = None
    owner: Link[Owner] | None = None

    class Settings:
        name = "wstack_products"


class Tracked(Document):
    name: str
    price: DecimalAnnotation
    quantity: int
    ratio: float
    active: bool
    tags: list[str]
    created: datetime.datetime
    address: Address
    notes: str | None = None
    owner: Link[Owner] | None = None

    class Settings:
        name = "wstack_tracked"
        use_state_management = True


Model = type[Product] | type[Tracked]
Item = Product | Tracked


def make_documents(model: Model, count: int) -> list[Item]:
    owner = bson.ObjectId()
    base = datetime.datetime(2026, 1, 1)
    return [
        model(
            name=f"product {i}",
            price=decimal.Decimal(f"{i}.25"),
            quantity=i,
            ratio=i / 7,
            active=i % 2 == 0,
            tags=["a", "b", "c"],
            created=base + datetime.timedelta(minutes=i),
            address=Address(city="city", zip="12345"),
            owner=Link(bson.DBRef("wstack_owners", owner), Owner),
        )
        for i in range(count)
    ]


def encode_all(documents: list[Item]) -> list[dict[str, Any]]:
    keep = documents[0].get_settings().keep_nulls
    return [Encoder.dump(d, keep_nulls=keep) for d in documents]


def timed_sync(call: Callable[[], object]) -> float:
    samples = []
    for _ in range(ROUNDS):
        gc.collect()
        gc.disable()
        try:
            start = time.perf_counter()
            call()
            samples.append(time.perf_counter() - start)
        finally:
            gc.enable()
    return statistics.median(samples)


async def timed_async(
    setup: Callable[[], Awaitable[Any]],
    run: Callable[[Any], Awaitable[object]],
) -> float:
    """Median seconds of run(setup()); setup is not timed."""
    samples = []
    for _ in range(ROUNDS):
        arg = await setup()
        gc.collect()
        start = time.perf_counter()
        await run(arg)
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


def line(label: str, seconds: float, total: float) -> None:
    print(
        f"  {label:<40}{seconds:>9.4f} s{seconds / total * 100:>7.1f} %"
        f"{seconds / DOCS * 1e6:>9.2f} us/doc"
    )


def report(
    title: str,
    total: float,
    encode: float,
    bson_time: float,
    driver: float,
    snapshot: float = 0.0,
    diff: float = 0.0,
) -> None:
    wire = max(driver - bson_time, 0.0)
    rest = total - encode - snapshot - diff - driver
    print(
        f"\n{title}: end to end {total:.4f} s ({total / DOCS * 1e6:.1f} us/doc)"
    )
    line("encode (Encoder.dump)", encode, total)
    if diff:
        line("diff (beanie_state.changes())", diff, total)
    if snapshot:
        line("snapshot (_record)", snapshot, total)
    line("bson encode (driver, C)", bson_time, total)
    line("wire: network, server, async driver", wire, total)
    line("rest: hooks, checks, queries, awaits", rest, total)


async def run_model(model: Model) -> None:
    label = "tracked" if model is Tracked else "plain"
    collection = model.get_pymongo_collection()
    tracked = model is Tracked

    async def clean() -> None:
        await collection.delete_many({})

    async def fresh() -> list[Item]:
        await clean()
        return make_documents(model, DOCS)

    async def stored() -> list[Item]:
        await clean()
        documents = make_documents(model, DOCS)
        await collection.insert_many(encode_all(documents))
        found = await model.find_all().to_list()
        return list(found)

    # Own layers, measured on documents in memory.
    sample = make_documents(model, DOCS)
    encode = timed_sync(lambda: encode_all(sample))
    payloads = encode_all(sample)
    bson_time = timed_sync(lambda: [bson.encode(p) for p in payloads])
    snapshot = timed_sync(lambda: [d.beanie_state._record() for d in sample])

    print(f"\n=== {label} class, {DOCS} documents, median of {ROUNDS} ===")

    # insert_many: one driver call for all documents.
    async def insert_batch(docs: Any) -> object:
        return await model.insert_many(docs)

    total = await timed_async(fresh, insert_batch)

    async def prepared() -> list[dict[str, Any]]:
        await clean()
        return [dict(p) for p in payloads]

    driver = await timed_async(
        prepared, lambda items: collection.insert_many(items)
    )
    report("insert_many", total, encode, bson_time, driver)

    # insert, one round trip per document.
    async def insert_each(docs: list[Item]) -> None:
        for d in docs:
            await d.insert()

    total = await timed_async(fresh, insert_each)

    async def driver_insert(items: list[dict[str, Any]]) -> None:
        for p in items:
            await collection.insert_one(p)

    driver = await timed_async(prepared, driver_insert)
    report(
        "insert",
        total,
        encode,
        bson_time,
        driver,
        snapshot if tracked else 0.0,
    )

    # replace.
    async def replace_each(docs: list[Item]) -> None:
        for d in docs:
            await d.replace()

    total = await timed_async(stored, replace_each)

    async def stored_payloads() -> list[dict[str, Any]]:
        docs = await stored()
        return [Encoder.dump(d, keep_nulls=True) for d in docs]

    async def driver_replace(items: list[dict[str, Any]]) -> None:
        for p in items:
            await collection.replace_one({"_id": p["_id"]}, p)

    driver = await timed_async(stored_payloads, driver_replace)
    report(
        "replace",
        total,
        encode,
        bson_time,
        driver,
        snapshot if tracked else 0.0,
    )

    # save, an upsert of the whole document.
    async def save_each(docs: list[Item]) -> None:
        for d in docs:
            await d.save()

    total = await timed_async(stored, save_each)

    async def driver_save(items: list[dict[str, Any]]) -> None:
        for p in items:
            await collection.update_one(
                {"_id": p["_id"]}, {"$set": p}, upsert=True
            )

    driver = await timed_async(stored_payloads, driver_save)
    report(
        "save",
        total,
        encode,
        bson_time,
        driver,
        snapshot if tracked else 0.0,
    )

    if not tracked:
        return

    # save_changes: one field changed in every document.
    async def changed() -> list[Item]:
        docs = await stored()
        for d in docs:
            d.quantity += 1
        return docs

    async def save_changes_each(docs: list[Item]) -> None:
        for d in docs:
            await d.save_changes()

    total = await timed_async(changed, save_changes_each)

    changed_docs = await changed()
    diff = timed_sync(lambda: [d.beanie_state.changes() for d in changed_docs])
    changes = [d.beanie_state.changes() for d in changed_docs]
    change_bson = timed_sync(lambda: [bson.encode(c) for c in changes])

    async def driver_changes_setup() -> list[tuple[Any, dict[str, Any]]]:
        docs = await changed()
        return [(d.id, d.beanie_state.changes()) for d in docs]

    async def driver_changes(
        items: list[tuple[Any, dict[str, Any]]],
    ) -> None:
        for doc_id, change in items:
            await collection.update_one({"_id": doc_id}, {"$set": change})

    driver = await timed_async(driver_changes_setup, driver_changes)
    report(
        "save_changes (one field changed)",
        total,
        0.0,
        change_bson,
        driver,
        snapshot,
        diff,
    )


async def main() -> None:
    client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("profile_write")
    try:
        await init_beanie(
            database=client[database_name],
            document_models=[Owner, Product, Tracked],
        )
        await run_model(Product)
        await run_model(Tracked)
    finally:
        await client.drop_database(database_name)


if __name__ == "__main__":
    asyncio.run(main())

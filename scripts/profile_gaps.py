"""The measurement gaps of the Rust and performance catalog (#188), one
section each, so a phase can be judged on all of them.

  1. aggregation read with a projection model (10000 rows)
  2. find with links (fetch_links) against the same find without
  3. hooks and actions on insert and save
  4. revision (use_revision) on its own
  5. building a query in a tight loop
  6. the heavy 1 MB document: scripts/bench_large_documents.py

Every number is microseconds per document (or per call), median of ROUNDS,
end to end through Beanie unless the line says "driver", which is the same
call made on the pymongo collection directly. The difference is what Beanie
and Pydantic add.

Needs a MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017),
a database with a new name on every run (profile_gaps_<hex>), dropped at the end. BEANIE_BENCH_DOCS sets N for the
one-by-one sections (default 1000, one round trip each); the bulk sections
use 10000.

    python scripts/profile_gaps.py
"""

import asyncio
import gc
import importlib
import os
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import bson
from bench_database import unique_database_name
from pydantic import BaseModel, Field
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie.actions import Insert, Replace, Save, after_event, before_event
from beanie.fields import PydanticObjectId
from beanie.operators import Eq

# the scripts are not a package: the models of the read stack script are
# loaded by name from this folder
sys.path.insert(0, str(Path(__file__).parent))
stack: Any = importlib.import_module("profile_read_stack")

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
DOCS = int(os.environ.get("BEANIE_BENCH_DOCS", "1000"))
BULK = 10000
ROUNDS = 7


class Row(BaseModel):
    id: PydanticObjectId = Field(alias="_id")
    name: str
    quantity: int


class Plain(Document):
    name: str
    quantity: int = 0

    class Settings:
        name = "gaps_plain"


class OneHook(Document):
    name: str
    quantity: int = 0

    @before_event(Insert)
    def _before(self) -> None:
        pass

    class Settings:
        name = "gaps_one_hook"


class ThreeHooks(Document):
    name: str
    quantity: int = 0

    @before_event([Insert, Replace, Save])
    def _before(self) -> None:
        pass

    @after_event([Insert, Replace, Save])
    async def _after(self) -> None:
        pass

    @before_event(Save)
    async def _before_save(self) -> None:
        pass

    class Settings:
        name = "gaps_three_hooks"


class Revised(Document):
    name: str
    quantity: int = 0

    class Settings:
        name = "gaps_revised"
        use_revision = True


async def driver_aggregate(
    collection: Any, pipeline: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    cursor = await collection.aggregate(pipeline)
    return cast(list[dict[str, Any]], await cursor.to_list())


def us(seconds: float, per: int) -> float:
    return seconds / per * 1e6


async def timed(
    run: Callable[[], Awaitable[object]],
    setup: Callable[[], Awaitable[object]] | None = None,
) -> float:
    samples = []
    for _ in range(ROUNDS):
        if setup is not None:
            await setup()
        gc.collect()
        start = time.perf_counter()
        await run()
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


def timed_sync(call: Callable[[], object], loops: int) -> float:
    samples = []
    for _ in range(ROUNDS):
        gc.collect()
        gc.disable()
        try:
            start = time.perf_counter()
            for _ in range(loops):
                call()
            samples.append((time.perf_counter() - start) / loops)
        finally:
            gc.enable()
    return statistics.median(samples)


def line(label: str, value: float, unit: str = "us/doc") -> None:
    print(f"  {label:<52}{value:>10.2f} {unit}")


async def aggregation(client: AsyncMongoClient[dict[str, Any]]) -> None:
    print(f"\n1. Aggregation read, projection model, {BULK} rows")
    await stack.Product.get_pymongo_collection().delete_many({})
    await stack.Product.insert_many(stack.make_products(BULK))
    collection = stack.Product.get_pymongo_collection()
    pipeline: list[dict[str, Any]] = [
        {"$match": {}},
        {"$project": {"name": 1, "quantity": 1}},
    ]
    driver = await timed(lambda: driver_aggregate(collection, pipeline))
    line("driver aggregate().to_list()", us(driver, BULK))
    total = await timed(
        lambda: stack.Product.aggregate(
            pipeline, projection_model=Row
        ).to_list()
    )
    line("Product.aggregate(projection_model=Row).to_list()", us(total, BULK))
    line("  added by Beanie and Pydantic", us(total - driver, BULK))
    find = await timed(lambda: stack.Product.find_all().project(Row).to_list())
    line("Product.find_all().project(Row).to_list()", us(find, BULK))
    full = await timed(lambda: stack.Product.find_all().to_list())
    line("Product.find_all().to_list() (whole documents)", us(full, BULK))


async def links() -> None:
    print(f"\n2. Find with links, {DOCS} documents")
    owner = stack.Owner(name="owner")
    await owner.insert()
    products = stack.make_products(DOCS)
    for product in products:
        product.owner = stack.Link(
            bson.DBRef("stack_owners", owner.id), stack.Owner
        )
    await stack.Product.get_pymongo_collection().delete_many({})
    await stack.Product.insert_many(products)
    without = await timed(lambda: stack.Product.find_all().to_list())
    line("find_all().to_list() (links not fetched)", us(without, DOCS))
    with_links = await timed(
        lambda: stack.Product.find_all(fetch_links=True).to_list()
    )
    line("find_all(fetch_links=True).to_list()", us(with_links, DOCS))
    collection = stack.Product.get_pymongo_collection()
    pipeline: list[dict[str, Any]] = [
        {
            "$lookup": {
                "from": "stack_owners",
                "localField": "owner.$id",
                "foreignField": "_id",
                "as": "owner",
            }
        }
    ]
    driver = await timed(lambda: driver_aggregate(collection, pipeline))
    line("driver $lookup aggregate (the server join)", us(driver, DOCS))
    line(
        "  Beanie share of the fetch_links read", us(with_links - driver, DOCS)
    )


async def hooks() -> None:
    print(f"\n3. Hooks and actions, {DOCS} documents, one by one")
    for model in (Plain, OneHook, ThreeHooks):
        collection = model.get_pymongo_collection()

        async def clear(collection: Any = collection) -> None:
            await collection.delete_many({})

        async def insert(model: Any = model) -> None:
            for i in range(DOCS):
                await model(name=f"n{i}").insert()

        t = await timed(insert, clear)
        line(f"{model.__name__}.insert()", us(t, DOCS))
    for model in (Plain, ThreeHooks):
        documents = await model.find_all().to_list()

        async def save(documents: Any = documents) -> None:
            for document in documents:
                await document.save()

        t = await timed(save)
        line(f"{model.__name__}.save()", us(t, DOCS))


async def revision() -> None:
    print(f"\n4. Revision on its own, {DOCS} documents, one by one")
    for model in (Plain, Revised):
        collection = model.get_pymongo_collection()

        async def clear(collection: Any = collection) -> None:
            await collection.delete_many({})

        async def insert(model: Any = model) -> None:
            for i in range(DOCS):
                await model(name=f"n{i}").insert()

        line(
            f"{model.__name__}.insert()", us(await timed(insert, clear), DOCS)
        )
        documents = await model.find_all().to_list()

        async def replace(documents: Any = documents) -> None:
            for document in documents:
                await document.replace()

        line(
            f"{model.__name__}.replace()",
            us(await timed(replace), DOCS),
        )


def query_building() -> None:
    print("\n5. Building a query (no database call)")
    calls = 20000

    def simple() -> object:
        return stack.Product.find(stack.Product.quantity > 5)

    def compound() -> object:
        return (
            stack.Product.find(
                stack.Product.quantity > 5,
                Eq(stack.Product.active, True),
                stack.Product.name == "x",
            )
            .sort("name")
            .limit(10)
        )

    def by_id() -> object:
        return stack.Product.find_one(stack.Product.id == PydanticObjectId())

    line("find(one condition)", timed_sync(simple, calls) * 1e6, "us/call")
    line(
        "find(three conditions).sort().limit()",
        timed_sync(compound, calls) * 1e6,
        "us/call",
    )
    line("find_one(id condition)", timed_sync(by_id, calls) * 1e6, "us/call")


async def main() -> None:
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("profile_gaps")
    try:
        await init_beanie(
            database=client[database_name],
            document_models=[
                stack.Owner,
                stack.Product,
                stack.Tracked,
                Plain,
                OneHook,
                ThreeHooks,
                Revised,
            ],
        )
        await aggregation(client)
        await links()
        await hooks()
        await revision()
        query_building()
        print("\n6. Heavy 1 MB document: run scripts/bench_large_documents.py")
    finally:
        await client.drop_database(database_name)
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())

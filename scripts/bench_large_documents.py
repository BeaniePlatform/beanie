"""Benchmark of reading and writing documents, with a focus on large ones.

Needs a MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017) and
works on any Beanie version, so the same file can be run before and after a
change. It uses a database with a new name on every run (bench_large_<hex>) and
drops it at the end.

    python scripts/bench_large_documents.py [rows_per_large_document]
"""

import asyncio
import datetime
import decimal
import gc
import os
import statistics
import sys
import time

from bench_database import unique_database_name
from pydantic import BaseModel
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie._odm.custom_types import DecimalAnnotation

ROWS = int(sys.argv[1]) if len(sys.argv) > 1 else 10000
LARGE_DOCS = 20
SMALL_DOCS = 500
DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")


class Row(BaseModel):
    idx: int
    name: str
    price: DecimalAnnotation
    ts: datetime.datetime
    tags: list[str]


class Large(Document):
    title: str
    owner: str
    seq: int
    rows: list[Row]

    class Settings:
        name = "large"


class Small(Document):
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"
    e: int = 5
    f: str = "f"
    g: int = 7
    h: str = "h"

    class Settings:
        name = "small"


def median_ms(runs: list[float], per: int = 1) -> float:
    return statistics.median(runs) / per * 1e3


async def timed(fn, repeat: int = 5) -> list[float]:
    runs = []
    for _ in range(repeat):
        gc.collect()
        start = time.perf_counter()
        await fn()
        runs.append(time.perf_counter() - start)
    return runs


async def main() -> None:
    client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("bench_large")
    try:
        await init_beanie(
            database=client[database_name], document_models=[Large, Small]
        )
        ts = datetime.datetime(2026, 1, 1)
        rows = [
            Row(
                idx=i,
                name=f"row-{i}",
                price=decimal.Decimal(f"{i}.25"),
                ts=ts,
                tags=["a", "b"],
            )
            for i in range(ROWS)
        ]
        await Large.insert_many(
            [
                Large(title=f"t{i}", owner="o", seq=i, rows=rows)
                for i in range(LARGE_DOCS)
            ]
        )
        await Small.insert_many([Small() for _ in range(SMALL_DOCS)])

        print(f"rows per large document: {ROWS}")

        obj = Small()
        names = list(Small.model_fields)
        loops = 20000

        def reads() -> None:
            for _ in range(loops):
                for name in names:
                    getattr(obj, name)

        start = time.perf_counter()
        reads()
        per_read = (time.perf_counter() - start) / (loops * len(names)) * 1e9
        print(f"attribute read of a Document        {per_read:8.0f} ns")

        start = time.perf_counter()
        for _ in range(20000):
            Small()
        print(
            f"create a small Document             "
            f"{(time.perf_counter() - start) / 20000 * 1e6:8.1f} us"
        )

        async def read_large() -> None:
            found = await Large.find_all().to_list()
            assert len(found) == LARGE_DOCS

        async def read_small() -> None:
            found = await Small.find_all().to_list()
            assert len(found) == SMALL_DOCS

        async def insert_large() -> None:
            await Large.insert_many(
                [
                    Large(title="x", owner="o", seq=i, rows=rows)
                    for i in range(5)
                ]
            )

        large = await timed(read_large, 3)
        print(
            f"read large documents                {median_ms(large, LARGE_DOCS):8.1f} ms/doc"
        )
        small = await timed(read_small, 5)
        print(
            f"read small documents                {median_ms(small, SMALL_DOCS) * 1e3:8.1f} us/doc"
        )
        inserts = await timed(insert_large, 3)
        print(
            f"insert large documents              {median_ms(inserts, 5):8.1f} ms/doc"
        )

    finally:
        await client.drop_database(database_name)
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())

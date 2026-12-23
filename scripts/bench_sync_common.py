"""Shared parts of scripts/bench_sync.py and scripts/bench_sync_bunnet.py (#398).

Both scripts must run the same operations on the same data, and Bunnet needs
its own virtual environment, so everything that is not specific to one
library lives here: the data set, the statistics, the thread runner.
"""

import itertools
import os
import random
import statistics
import threading
import time
import tracemalloc
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from bench_database import unique_database_name

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
# A database named in BEANIE_BENCH_DATABASE (the parent run hands its name to
# the child processes) is never dropped; otherwise the name is new per run and
# the top-level script drops it at the end.
GIVEN_DB = os.environ.get("BEANIE_BENCH_DATABASE") or None
DB = GIVEN_DB or unique_database_name("bench_sync")
COLLECTION = "items"
DOCS = 20000
CATEGORIES = 20  # DOCS / CATEGORIES = 1000 documents per category
CREATED = datetime(2026, 1, 1)


def make_docs() -> list[dict[str, Any]]:
    rng = random.Random(7)
    return [
        {
            "sku": f"sku-{i:06d}",
            "name": f"Item number {i}",
            "category": f"cat-{i % CATEGORIES}",
            "price": round(rng.uniform(1, 500), 2),
            "stock": rng.randint(0, 1000),
            "tags": [f"t{rng.randint(0, 50)}" for _ in range(3)],
            "created": CREATED + timedelta(minutes=i),
        }
        for i in range(DOCS)
    ]


def new_doc(sku: str) -> dict[str, Any]:
    """A document for the insert measurement (category 'ins')."""
    return {
        "sku": sku,
        "name": "inserted",
        "category": "ins",
        "price": 1.0,
        "stock": 1,
        "tags": ["a", "b", "c"],
        "created": CREATED,
    }


def seed(dsn: str = DSN) -> tuple[list[Any], list[str], list[str]]:
    """Fill the collection once (the same documents for every library).
    Returns ids, skus and categories to look up."""
    from pymongo import MongoClient

    client: MongoClient[dict[str, Any]] = MongoClient(dsn)
    coll = client[DB][COLLECTION]
    if coll.count_documents({"category": {"$ne": "ins"}}) != DOCS:
        coll.drop()
        coll.insert_many(make_docs())
        coll.create_index("sku", unique=True)
        coll.create_index("category")
    coll.delete_many({"category": "ins"})
    rows = list(coll.find({}, {"sku": 1}).limit(5000))
    client.close()
    ids = [row["_id"] for row in rows]
    skus = [row["sku"] for row in rows]
    categories = [f"cat-{i}" for i in range(CATEGORIES)]
    return ids, skus, categories


def drop_database(dsn: str = DSN) -> None:
    """Drop the database of this run, unless the user named it."""
    if GIVEN_DB is not None:
        return
    from pymongo import MongoClient

    client: MongoClient[dict[str, Any]] = MongoClient(dsn)
    try:
        client.drop_database(DB)
    finally:
        client.close()


def forever(items: list[Any]) -> Callable[[], Any]:
    """A thread-safe 'next item' function that cycles through `items`."""
    cycle = itertools.cycle(items)
    return lambda: next(cycle)


def summarize(samples_ns: list[int]) -> dict[str, float]:
    ordered = sorted(samples_ns)
    count = len(ordered)

    def pct(p: float) -> float:
        return ordered[min(count - 1, int(p / 100 * count))] / 1000

    return {
        "n": count,
        "median_us": statistics.median(ordered) / 1000,
        "p95_us": pct(95),
        "p99_us": pct(99),
        "mean_us": statistics.fmean(ordered) / 1000,
    }


Block = Callable[[int], list[int]]  # n calls -> n durations in ns


def sync_block(call: Callable[[], Any]) -> Block:
    def block(count: int) -> list[int]:
        out: list[int] = []
        for _ in range(count):
            start = time.perf_counter_ns()
            call()
            out.append(time.perf_counter_ns() - start)
        return out

    return block


def measure_interleaved(
    variants: dict[str, Block],
    calls: int,
    rounds: int = 5,
    warmup: int = 50,
) -> dict[str, dict[str, float]]:
    """Time the variants in turns (a block of calls each, `rounds` times) so
    that a drift of the machine hits every variant the same way."""
    samples: dict[str, list[int]] = {name: [] for name in variants}
    for block in variants.values():
        block(warmup)
    per_round = max(1, calls // rounds)
    for _ in range(rounds):
        for name, block in variants.items():
            samples[name].extend(block(per_round))
    return {name: summarize(values) for name, values in samples.items()}


def run_threads(
    call: Callable[[], Any],
    threads: int,
    seconds: float,
    background: Callable[[], Any] | None = None,
    warmup: float = 0.5,
) -> dict[str, float]:
    """`threads` threads call `call` in a loop for `seconds`. With
    `background`, one more thread calls it in a loop meanwhile (a slow
    neighbour). Returns calls per second and the latency percentiles."""

    def phase(length: float) -> tuple[list[list[int]], float]:
        gate = threading.Barrier(threads + 1)
        results: list[list[int]] = [[] for _ in range(threads)]
        halt = threading.Event()

        def worker(slot: int) -> None:
            out = results[slot]
            gate.wait()
            end = time.perf_counter_ns() + int(length * 1e9)
            while True:
                start = time.perf_counter_ns()
                if start >= end:
                    break
                call()
                out.append(time.perf_counter_ns() - start)

        def neighbour() -> None:
            assert background is not None
            while not halt.is_set():
                background()

        pool = [
            threading.Thread(target=worker, args=(i,)) for i in range(threads)
        ]
        extra = threading.Thread(target=neighbour) if background else None
        for thread in pool:
            thread.start()
        if extra is not None:
            extra.start()
        gate.wait()
        began = time.perf_counter()
        for thread in pool:
            thread.join()
        wall = time.perf_counter() - began
        halt.set()
        if extra is not None:
            extra.join()
        return results, wall

    phase(warmup)
    results, wall = phase(seconds)
    flat = [value for part in results for value in part]
    summary = summarize(flat)
    summary["per_sec"] = len(flat) / wall
    summary["threads"] = threads
    return summary


def peak_kib(call: Callable[[], Any]) -> float:
    """Peak Python memory (KiB) while `call` runs, all threads included."""
    tracemalloc.start()
    try:
        keep = call()
        _, peak = tracemalloc.get_traced_memory()
        del keep
    finally:
        tracemalloc.stop()
    return peak / 1024


def machine() -> dict[str, str]:
    import platform
    import sys

    import pymongo

    return {
        "python": sys.version.split()[0],
        "pymongo": pymongo.version,
        "os": platform.platform(),
        "cpu": platform.processor(),
        "cores": str(os.cpu_count()),
    }

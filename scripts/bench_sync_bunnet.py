"""Bunnet half of the beanie.sync.run benchmark (#398).

Run it in a separate virtual environment with Bunnet 1.3.0 (it does not
install next to Beanie v3), after or before scripts/bench_sync.py. It runs
the same operations on the same data and writes a JSON file that
bench_sync.py merges into its tables. Its database has a new name on every run
and is dropped at the end (see bench_sync_common.py):

    python scripts/bench_sync_bunnet.py --json bunnet.json [--quick]
"""

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import bench_sync_common as common
import bunnet
from bunnet import Document, init_bunnet
from pymongo import MongoClient


class Item(Document):
    sku: str
    name: str
    category: str
    price: float
    stock: int
    tags: list[str]
    created: datetime

    class Settings:
        name = common.COLLECTION


SLOW_FILTER = {"sku": "sku-000001", "$where": "sleep(100) || true"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", required=True)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    scale = 10 if args.quick else 1
    seconds = 1.0 if args.quick else 4.0

    ids, skus, categories = common.seed()
    client: MongoClient[dict[str, Any]] = MongoClient(common.DSN)
    init_bunnet(database=client[common.DB], document_models=[Item])
    next_id, next_sku, next_cat = (
        common.forever(ids),
        common.forever(skus),
        common.forever(categories),
    )
    counter = iter(range(10**9))

    def find_one() -> Any:
        return Item.find_one(Item.sku == next_sku()).run()

    def insert() -> Any:
        return Item(**common.new_doc(f"ins-bunnet-{next(counter)}")).insert()

    calls = {
        "find_one": find_one,
        "get": lambda: Item.get(next_id()).run(),
        "insert": insert,
        "count": lambda: Item.find(Item.category == next_cat()).count(),
        "to_list_100": lambda: (
            Item.find(Item.category == next_cat()).limit(100).to_list()
        ),
        "to_list_1000": lambda: (
            Item.find(Item.category == next_cat()).limit(1000).to_list()
        ),
    }
    sizes = {
        "find_one": 3000,
        "get": 3000,
        "insert": 2000,
        "count": 3000,
        "to_list_100": 600,
        "to_list_1000": 150,
    }

    results: dict[str, Any] = {"machine": common.machine()}
    results["machine"]["bunnet"] = getattr(bunnet, "__version__", "?")

    # A: one call at a time from the main thread
    results["A"] = {}
    for name, call in calls.items():
        stats = common.measure_interleaved(
            {"bunnet": common.sync_block(call)}, max(50, sizes[name] // scale)
        )
        results["A"][name] = stats
        print("A", name, round(stats["bunnet"]["median_us"], 1), "us")
    client[common.DB][common.COLLECTION].delete_many({"category": "ins"})

    # B: threads
    results["B"] = {}
    for threads in (1, 4, 16, 64):
        loaded = common.run_threads(find_one, threads, seconds)
        results["B"][str(threads)] = {"bunnet": loaded}
        print("B", threads, round(loaded["per_sec"]), "calls/s")

    # B2: a slow neighbour (client CPU: 10000 documents; server wait: 100 ms)
    def slow_cpu() -> Any:
        return Item.find().limit(10000).to_list()

    def slow_wait() -> Any:
        return Item.find(SLOW_FILTER).limit(1).to_list()

    results["B2"] = {
        "alone": common.run_threads(find_one, 16, seconds),
        "slow_cpu": common.run_threads(
            find_one, 16, seconds, background=slow_cpu
        ),
        "slow_wait": common.run_threads(
            find_one, 16, seconds, background=slow_wait
        ),
    }

    # C: 10000 documents
    results["C"] = {}
    big = common.sync_block(slow_cpu)
    results["C"]["bunnet"] = {
        **common.measure_interleaved(
            {"bunnet": big}, max(5, 25 // scale), rounds=5, warmup=2
        )["bunnet"],
        "peak_kib": common.peak_kib(slow_cpu),
    }

    # D: cost of the first call (connect)
    started = time.perf_counter()
    cold: MongoClient[dict[str, Any]] = MongoClient(common.DSN)
    init_bunnet(database=cold[common.DB], document_models=[Item])
    Item.find_one(Item.sku == "sku-000001").run()
    results["D"] = {"first_call_ms": (time.perf_counter() - started) * 1000}

    Path(args.json).write_text(json.dumps(results, indent=1))
    print("written", args.json)


if __name__ == "__main__":
    try:
        main()
    finally:
        common.drop_database()

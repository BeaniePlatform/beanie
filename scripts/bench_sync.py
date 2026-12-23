"""Benchmark of beanie.sync.run (#398): overhead, throughput, big results,
start and fork costs, and the same operations on Bunnet and plain pymongo.

Needs a local MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017);
it uses a database with a new name on every run (bench_sync_<hex>), dropped
at the end, or the one in BEANIE_BENCH_DATABASE, which is never dropped. Bunnet runs in its own virtual
environment (scripts/bench_sync_bunnet.py) and its numbers are merged in:

    python scripts/bench_sync.py --json beanie.json [--quick] [--only A,B]
    python scripts/bench_sync.py --json beanie.json --bunnet-json bunnet.json

Sections: A one call at a time, B threads, B2 a slow neighbour, C 10000
documents, D first call / stop / fork, E ideas (run_all, pool size, timeout,
the hop itself). Compare the ratios between the columns, not the digits.
"""

import argparse
import asyncio
import itertools
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import bench_sync_common as common
from pymongo import AsyncMongoClient, MongoClient

from beanie import Document, init_beanie
from beanie.sync import _bridge, run, stop

SLOW_FILTER = {"sku": "sku-000001", "$where": "sleep(100) || true"}
THREADS = (1, 4, 16, 64)


class ItemLoop(Document):
    """Used from `await` inside a loop that the benchmark owns."""

    sku: str
    name: str
    category: str
    price: float
    stock: int
    tags: list[str]
    created: datetime

    class Settings:
        name = common.COLLECTION


class ItemBridge(Document):
    """Used through beanie.sync.run (the same fields, the same collection)."""

    sku: str
    name: str
    category: str
    price: float
    stock: int
    tags: list[str]
    created: datetime

    class Settings:
        name = common.COLLECTION


def round_robin(
    bridges: list[_bridge.Bridge],
    models: list[Any],
    next_sku: Callable[[], str],
) -> Callable[[], Any]:
    """A call that goes to the loops in turn."""
    turn = itertools.count()

    def call() -> Any:
        slot = next(turn) % len(bridges)
        model = models[slot]
        return bridges[slot].run(model.find_one(model.sku == next_sku()), None)

    return call


def extra_model(name: str) -> type[Document]:
    """One more copy of the model, for a loop of its own (section F)."""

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

    Item.__name__ = Item.__qualname__ = name
    return Item


async def noop() -> None:
    """The smallest call: one trip through the event loop, no database."""
    await asyncio.sleep(0)


async def connect(
    model: type[Document], **options: Any
) -> AsyncMongoClient[dict[str, Any]]:
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
        common.DSN, **options
    )
    await init_beanie(database=client[common.DB], document_models=[model])
    return client


def async_block(
    loop: asyncio.AbstractEventLoop, make: Callable[[], Awaitable[Any]]
) -> common.Block:
    async def block(count: int) -> list[int]:
        out: list[int] = []
        for _ in range(count):
            start = time.perf_counter_ns()
            await make()
            out.append(time.perf_counter_ns() - start)
        return out

    return lambda count: loop.run_until_complete(block(count))


def tasks_in_loop(
    loop: asyncio.AbstractEventLoop,
    make: Callable[[], Awaitable[Any]],
    tasks: int,
    seconds: float,
) -> dict[str, float]:
    """`tasks` coroutines call `make` in a loop inside one event loop (no
    thread hop): the ceiling of what one loop can do."""

    async def worker(end: float, out: list[int]) -> None:
        while True:
            start = time.perf_counter_ns()
            if start >= end:
                return
            await make()
            out.append(time.perf_counter_ns() - start)

    async def phase(length: float) -> tuple[list[int], float]:
        outs: list[list[int]] = [[] for _ in range(tasks)]
        end = time.perf_counter_ns() + int(length * 1e9)
        began = time.perf_counter()
        await asyncio.gather(*(worker(end, out) for out in outs))
        return [v for out in outs for v in out], time.perf_counter() - began

    loop.run_until_complete(phase(0.5))
    values, wall = loop.run_until_complete(phase(seconds))
    summary = common.summarize(values)
    summary["per_sec"] = len(values) / wall
    summary["threads"] = tasks
    return summary


class Lookup:
    """Keys to look up, shared by every variant."""

    def __init__(self, ids: list[Any], skus: list[str], cats: list[str]):
        self.next_id = common.forever(ids)
        self.next_sku = common.forever(skus)
        self.next_cat = common.forever(cats)
        self.counter = iter(range(10**9))


def beanie_calls(
    model: Any, look: Lookup, prefix: str
) -> dict[str, Callable[[], Awaitable[Any]]]:
    async def insert() -> None:
        await model(**common.new_doc(f"{prefix}{next(look.counter)}")).insert()

    return {
        "noop": noop,
        "find_one": lambda: model.find_one(model.sku == look.next_sku()),
        "get": lambda: model.get(look.next_id()),
        "insert": insert,
        "count": lambda: model.find(model.category == look.next_cat()).count(),
        "to_list_100": lambda: (
            model.find(model.category == look.next_cat()).limit(100).to_list()
        ),
        "to_list_1000": lambda: (
            model.find(model.category == look.next_cat()).limit(1000).to_list()
        ),
    }


def raw_sync_calls(coll: Any, look: Lookup) -> dict[str, Callable[[], Any]]:
    return {
        "find_one": lambda: coll.find_one({"sku": look.next_sku()}),
        "get": lambda: coll.find_one({"_id": look.next_id()}),
        "insert": lambda: coll.insert_one(
            common.new_doc(f"ins-raw-{next(look.counter)}")
        ),
        "count": lambda: coll.count_documents({"category": look.next_cat()}),
        "to_list_100": lambda: list(
            coll.find({"category": look.next_cat()}).limit(100)
        ),
        "to_list_1000": lambda: list(
            coll.find({"category": look.next_cat()}).limit(1000)
        ),
    }


def raw_async_calls(
    coll: Any, look: Lookup
) -> dict[str, Callable[[], Awaitable[Any]]]:
    return {
        "find_one": lambda: coll.find_one({"sku": look.next_sku()}),
        "get": lambda: coll.find_one({"_id": look.next_id()}),
        "insert": lambda: coll.insert_one(
            common.new_doc(f"ins-rawa-{next(look.counter)}")
        ),
        "count": lambda: coll.count_documents({"category": look.next_cat()}),
        "to_list_100": lambda: (
            coll.find({"category": look.next_cat()}).limit(100).to_list()
        ),
        "to_list_1000": lambda: (
            coll.find({"category": look.next_cat()}).limit(1000).to_list()
        ),
    }


SIZES = {
    "noop": 20000,
    "find_one": 3000,
    "get": 3000,
    "insert": 2000,
    "count": 3000,
    "to_list_100": 600,
    "to_list_1000": 150,
}


class Bench:
    def __init__(self, scale: int, seconds: float):
        self.scale = scale
        self.seconds = seconds
        ids, skus, cats = common.seed()
        self.ids, self.skus, self.cats = ids, skus, cats
        self.look = Lookup(ids, skus, cats)
        self.sync_client: MongoClient[dict[str, Any]] = MongoClient(common.DSN)
        self.coll = self.sync_client[common.DB][common.COLLECTION]
        self.aloop = asyncio.new_event_loop()
        self.loop_client = self.aloop.run_until_complete(connect(ItemLoop))
        self.bridge_client = run(connect(ItemBridge))
        self.loop_coll = self.loop_client[common.DB][common.COLLECTION]
        self.in_loop = beanie_calls(ItemLoop, self.look, "ins-await-")
        self.in_bridge = beanie_calls(ItemBridge, self.look, "ins-run-")
        self.raw_sync = raw_sync_calls(self.coll, self.look)
        self.raw_async = raw_async_calls(self.loop_coll, self.look)
        self.results: dict[str, Any] = {"machine": common.machine()}

    def n(self, count: int) -> int:
        return max(40, count // self.scale)

    def bridge_block(self, make: Callable[[], Awaitable[Any]]) -> common.Block:
        return common.sync_block(lambda: run(make()))

    def clean(self) -> None:
        self.coll.delete_many({"category": "ins"})

    # A ---------------------------------------------------------------
    def section_a(self) -> None:
        out: dict[str, Any] = {}
        for op, size in SIZES.items():
            variants: dict[str, common.Block] = {}
            if op in self.raw_sync:
                variants["pymongo_sync"] = common.sync_block(self.raw_sync[op])
                variants["pymongo_async"] = async_block(
                    self.aloop, self.raw_async[op]
                )
            variants["beanie_await"] = async_block(
                self.aloop, self.in_loop[op]
            )
            variants["beanie_run"] = self.bridge_block(self.in_bridge[op])
            out[op] = common.measure_interleaved(variants, self.n(size))
            print(
                "A", op, {k: round(v["median_us"]) for k, v in out[op].items()}
            )
        self.clean()
        self.results["A"] = out

    # B ---------------------------------------------------------------
    def section_b(self) -> None:
        look = self.look
        out: dict[str, Any] = {}
        for threads in THREADS:
            row: dict[str, Any] = {}
            row["pymongo_sync"] = common.run_threads(
                lambda: self.coll.find_one({"sku": look.next_sku()}),
                threads,
                self.seconds,
            )
            row["beanie_run"] = common.run_threads(
                lambda: run(
                    ItemBridge.find_one(ItemBridge.sku == look.next_sku())
                ),
                threads,
                self.seconds,
            )
            row["beanie_loop"] = tasks_in_loop(
                self.aloop,
                self.in_loop["find_one"],
                threads,
                self.seconds,
            )
            out[str(threads)] = row
            print(
                "B", threads, {k: round(v["per_sec"]) for k, v in row.items()}
            )
        self.results["B"] = out

    def section_b2(self) -> None:
        look = self.look

        def small_run() -> Any:
            return run(ItemBridge.find_one(ItemBridge.sku == look.next_sku()))

        def small_raw() -> Any:
            return self.coll.find_one({"sku": look.next_sku()})

        slow: dict[str, dict[str, Callable[[], Any]]] = {
            "beanie_run": {
                "slow_cpu": lambda: run(
                    ItemBridge.find().limit(10000).to_list()
                ),
                "slow_wait": lambda: run(
                    ItemBridge.find(SLOW_FILTER).limit(1).to_list()
                ),
            },
            "pymongo_sync": {
                "slow_cpu": lambda: list(self.coll.find().limit(10000)),
                "slow_wait": lambda: list(
                    self.coll.find(SLOW_FILTER).limit(1)
                ),
            },
        }
        out: dict[str, Any] = {}
        for name, small in (
            ("beanie_run", small_run),
            ("pymongo_sync", small_raw),
        ):
            out[name] = {
                "alone": common.run_threads(small, 16, self.seconds),
                "slow_cpu": common.run_threads(
                    small,
                    16,
                    self.seconds,
                    background=slow[name]["slow_cpu"],
                ),
                "slow_wait": common.run_threads(
                    small,
                    16,
                    self.seconds,
                    background=slow[name]["slow_wait"],
                ),
            }
            print(
                "B2",
                name,
                {k: round(v["p99_us"]) for k, v in out[name].items()},
            )
        self.results["B2"] = out

    # C ---------------------------------------------------------------
    def section_c(self) -> None:
        calls: dict[str, Callable[[], Any]] = {
            "pymongo_sync": lambda: list(self.coll.find().limit(10000)),
            "pymongo_async": lambda: self.aloop.run_until_complete(
                self.loop_coll.find().limit(10000).to_list()
            ),
            "beanie_await": lambda: self.aloop.run_until_complete(
                ItemLoop.find().limit(10000).to_list()
            ),
            "beanie_run": lambda: run(
                ItemBridge.find().limit(10000).to_list()
            ),
        }
        timing = common.measure_interleaved(
            {name: common.sync_block(call) for name, call in calls.items()},
            max(10, 25 // self.scale),
            rounds=5,
            warmup=2,
        )
        out = {
            name: {**timing[name], "peak_kib": common.peak_kib(call)}
            for name, call in calls.items()
        }
        print("C", {k: round(v["median_us"] / 1000) for k, v in out.items()})
        self.results["C"] = out

    # D ---------------------------------------------------------------
    def section_d(self) -> None:
        out: dict[str, Any] = {}
        cold = []
        for _ in range(10 if self.scale == 1 else 3):
            proc = subprocess.run(
                [sys.executable, __file__, "--child", "cold"],
                env={**os.environ, "BEANIE_BENCH_DATABASE": common.DB},
                capture_output=True,
                text=True,
                check=True,
            )
            cold.append(json.loads(proc.stdout.strip().splitlines()[-1]))
        out["cold"] = {
            key: statistics.median(item[key] for item in cold)
            for key in cold[0]
        }
        imports = []
        for _ in range(5):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import time; t = time.perf_counter(); "
                    "import beanie.sync; "
                    "print((time.perf_counter() - t) * 1000)",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            imports.append(float(proc.stdout.strip()))
        out["cold"]["import_beanie_ms"] = statistics.median(imports)
        stops: list[float] = []
        restarts: list[float] = []
        for _ in range(30 if self.scale == 1 else 5):
            run(noop())
            began = time.perf_counter()
            stop()
            stops.append((time.perf_counter() - began) * 1000)
            began = time.perf_counter()
            run(noop())
            restarts.append((time.perf_counter() - began) * 1000)
        out["stop_ms"] = statistics.median(stops)
        out["restart_ms"] = statistics.median(restarts)
        # stop() closed the loop that owns the client: connect again
        self.bridge_client = run(connect(ItemBridge))
        fork = getattr(os, "fork", None)  # not on Windows
        if fork is not None:
            out["fork"] = self.fork_costs(fork)
        print("D", out)
        self.results["D"] = out

    def fork_costs(self, fork: Callable[[], int]) -> dict[str, float]:
        """Parent has a running bridge and a connected client, as a gunicorn
        master with preload would; the child must start its own."""
        rounds: list[dict[str, float]] = []
        for _ in range(10 if self.scale == 1 else 3):
            run(ItemBridge.find_one(ItemBridge.sku == "sku-000001"))
            read, write = os.pipe()
            began = time.perf_counter()
            pid = fork()
            if pid == 0:
                os.close(read)
                started = time.perf_counter()
                run(noop())
                first = (time.perf_counter() - started) * 1000
                started = time.perf_counter()
                run(connect(ItemBridge))
                connected = (time.perf_counter() - started) * 1000
                started = time.perf_counter()
                run(ItemBridge.find_one(ItemBridge.sku == "sku-000001"))
                query = (time.perf_counter() - started) * 1000
                os.write(
                    write,
                    json.dumps(
                        {
                            "first_run_ms": first,
                            "connect_ms": connected,
                            "first_query_ms": query,
                        }
                    ).encode(),
                )
                os._exit(0)
            fork_ms = (time.perf_counter() - began) * 1000
            os.close(write)
            data = b""
            while chunk := os.read(read, 4096):
                data += chunk
            os.close(read)
            os.waitpid(pid, 0)
            item = json.loads(data)
            item["fork_call_ms"] = fork_ms
            rounds.append(item)
        return {
            key: statistics.median(item[key] for item in rounds)
            for key in rounds[0]
        }

    # E ---------------------------------------------------------------
    def section_e(self) -> None:
        out: dict[str, Any] = {}
        # E1: several independent calls, in one hop or one by one
        batches: dict[str, Any] = {}
        for size in (10, 50):

            def sequential(size: int = size) -> None:
                for _ in range(size):
                    run(self.in_bridge["find_one"]())

            async def gathered(size: int = size) -> list[Any]:
                return await asyncio.gather(
                    *(self.in_bridge["find_one"]() for _ in range(size))
                )

            async def gathered_loop(size: int = size) -> list[Any]:
                return await asyncio.gather(
                    *(self.in_loop["find_one"]() for _ in range(size))
                )

            batches[str(size)] = common.measure_interleaved(
                {
                    "run_each": common.sync_block(sequential),
                    "run_gather": common.sync_block(lambda: run(gathered())),
                    "await_gather": async_block(self.aloop, gathered_loop),
                },
                self.n(200),
                warmup=5,
            )
            print(
                "E1",
                size,
                {
                    k: round(v["median_us"])
                    for k, v in batches[str(size)].items()
                },
            )
        out["batch"] = batches
        # E3: the cost of timeout=
        out["timeout"] = common.measure_interleaved(
            {
                "no_timeout": self.bridge_block(self.in_bridge["find_one"]),
                "timeout": common.sync_block(
                    lambda: run(self.in_bridge["find_one"](), timeout=30)
                ),
            },
            self.n(3000),
        )
        # E4: the hop itself, and a lighter hop
        loop = _bridge.default.loop
        assert loop is not None

        def raw_hop(make: Callable[[], Any]) -> Any:
            import concurrent.futures as cf

            future: cf.Future[Any] = asyncio.run_coroutine_threadsafe(
                make(), loop
            )
            return future.result()

        def event_hop(make: Callable[[], Any]) -> Any:
            done = threading.Event()
            box: list[asyncio.Future[Any]] = []

            def start() -> None:
                task = asyncio.ensure_future(make(), loop=loop)

                def finished(finished_task: asyncio.Future[Any]) -> None:
                    box.append(finished_task)
                    done.set()

                task.add_done_callback(finished)

            loop.call_soon_threadsafe(start)
            done.wait()
            return box[0].result()

        async def read_one() -> Any:
            return await self.in_bridge["find_one"]()

        out["hop"] = common.measure_interleaved(
            {
                "run_noop": common.sync_block(lambda: run(noop())),
                "raw_threadsafe_noop": common.sync_block(
                    lambda: raw_hop(noop)
                ),
                "event_hop_noop": common.sync_block(lambda: event_hop(noop)),
                "run_find_one": common.sync_block(lambda: run(read_one())),
                "event_hop_find_one": common.sync_block(
                    lambda: event_hop(read_one)
                ),
            },
            self.n(10000),
        )
        # E5: eager tasks on the bridge loop (3.12+)
        eager = getattr(asyncio, "eager_task_factory", None)
        if eager is not None:
            before = common.measure_interleaved(
                {
                    "noop": self.bridge_block(noop),
                    "find_one": self.bridge_block(self.in_bridge["find_one"]),
                },
                self.n(5000),
            )
            loop.call_soon_threadsafe(loop.set_task_factory, eager)
            time.sleep(0.1)
            after = common.measure_interleaved(
                {
                    "noop": self.bridge_block(noop),
                    "find_one": self.bridge_block(self.in_bridge["find_one"]),
                },
                self.n(5000),
            )
            loop.call_soon_threadsafe(loop.set_task_factory, None)
            time.sleep(0.1)
            out["eager"] = {"before": before, "after": after}
        # E2: pool size, 64 threads
        pools: dict[str, Any] = {}
        look = self.look
        for size in (10, 100, 200):
            run(self.bridge_client.close())
            self.bridge_client = run(connect(ItemBridge, maxPoolSize=size))
            pools[str(size)] = common.run_threads(
                lambda: run(
                    ItemBridge.find_one(ItemBridge.sku == look.next_sku())
                ),
                64,
                self.seconds,
            )
            print("E2", size, round(pools[str(size)]["per_sec"]))
        out["pool"] = pools
        self.results["E"] = out

    # F ---------------------------------------------------------------
    def section_f(self) -> None:
        """Where does one loop saturate? Serve the same calls from 1, 2
        and 4 loops (each in a thread of its own, with its own client and
        its own copy of the model) and compare the throughput."""
        look = self.look
        out: dict[str, Any] = {}
        for loops in (1, 2, 4):
            bridges = [_bridge.Bridge(f"bench-loop-{i}") for i in range(loops)]
            models = [extra_model(f"ItemLoop{i}") for i in range(loops)]
            clients = [
                bridge.run(connect(model), None)
                for bridge, model in zip(bridges, models, strict=True)
            ]
            call = round_robin(bridges, models, look.next_sku)

            row: dict[str, Any] = {}
            for threads in (16, 64):
                row[str(threads)] = common.run_threads(
                    call, threads, self.seconds
                )
            out[str(loops)] = row
            print(
                "F",
                loops,
                {k: round(v["per_sec"]) for k, v in row.items()},
            )
            for bridge, client in zip(bridges, clients, strict=True):
                bridge.run(client.close(), None)
                bridge.stop()
        self.results["F"] = out

    def close(self) -> None:
        self.clean()
        run(self.bridge_client.close())
        stop()
        self.aloop.run_until_complete(self.loop_client.close())
        self.sync_client.close()


def child_cold() -> None:
    """One fresh process: what the first call of a program costs."""
    child_run = run
    started = time.perf_counter()
    child_run(noop())
    first_noop = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    child_run(noop())
    second_noop = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    child_run(connect(ItemBridge))
    connect_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    child_run(ItemBridge.find_one(ItemBridge.sku == "sku-000001"))
    first_query = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    child_run(ItemBridge.find_one(ItemBridge.sku == "sku-000002"))
    second_query = (time.perf_counter() - started) * 1000
    print(
        json.dumps(
            {
                "first_run_noop_ms": first_noop,
                "second_run_noop_ms": second_noop,
                "connect_and_init_ms": connect_ms,
                "first_query_ms": first_query,
                "second_query_ms": second_query,
            }
        )
    )


# --- markdown ----------------------------------------------------------


def ms(us: float) -> str:
    return f"{us / 1000:.2f}" if us >= 1000 else f"{us / 1000:.3f}"


def us(value: float) -> str:
    return f"{value:.0f}"


def table(head: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(head) + " |",
        "|" + "|".join("---" for _ in head) + "|",
    ]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def render(res: dict[str, Any], bunnet: dict[str, Any] | None) -> str:
    out: list[str] = []
    machine = res["machine"]
    out.append(
        f"Machine: {machine['cpu']}, {machine['cores']} threads, "
        f"{machine['os']}; Python {machine['python']}, "
        f"pymongo {machine['pymongo']}"
    )
    if "A" in res:
        rows = []
        for op, variants in res["A"].items():
            merged = dict(variants)
            if bunnet and op in bunnet.get("A", {}):
                merged["bunnet"] = bunnet["A"][op]["bunnet"]
            cells = [op]
            for name in (
                "pymongo_sync",
                "pymongo_async",
                "bunnet",
                "beanie_await",
                "beanie_run",
            ):
                cells.append(
                    us(merged[name]["median_us"]) if name in merged else "-"
                )
            run_us = merged["beanie_run"]["median_us"]
            wait_us = merged["beanie_await"]["median_us"]
            cells.append(us(run_us - wait_us))
            cells.append(
                "-" if wait_us < 5 else f"{(run_us / wait_us - 1) * 100:.0f}%"
            )
            cells.append(
                f"{run_us / merged['bunnet']['median_us']:.2f}"
                if "bunnet" in merged
                else "-"
            )
            rows.append(cells)
        out.append(
            "A. One call at a time, median microseconds\n\n"
            + table(
                [
                    "operation",
                    "pymongo sync",
                    "pymongo async",
                    "Bunnet",
                    "Beanie await",
                    "Beanie run()",
                    "run() minus await",
                    "run() over await",
                    "run() / Bunnet",
                ],
                rows,
            )
        )
        tails = []
        for op, variants in res["A"].items():
            for name in ("beanie_await", "beanie_run"):
                v = variants[name]
                tails.append(
                    [
                        op,
                        name,
                        us(v["median_us"]),
                        us(v["p95_us"]),
                        us(v["p99_us"]),
                    ]
                )
        out.append(
            "A2. Percentiles of the same calls, microseconds\n\n"
            + table(["operation", "variant", "p50", "p95", "p99"], tails)
        )
    if "B" in res:
        rows = []
        for threads, variants in res["B"].items():
            merged = dict(variants)
            if bunnet and threads in bunnet.get("B", {}):
                merged["bunnet"] = bunnet["B"][threads]["bunnet"]
            row = [threads]
            for name in (
                "pymongo_sync",
                "bunnet",
                "beanie_run",
                "beanie_loop",
            ):
                row.append(
                    f"{merged[name]['per_sec']:.0f}" if name in merged else "-"
                )
            row.append(
                f"{merged['beanie_run']['per_sec'] / merged['bunnet']['per_sec']:.2f}"
                if "bunnet" in merged
                else "-"
            )
            rows.append(row)
        out.append(
            "B. Throughput, find_one by sku, calls per second\n\n"
            + table(
                [
                    "threads",
                    "pymongo sync",
                    "Bunnet",
                    "Beanie run()",
                    "Beanie, tasks in one loop (no hop)",
                    "run() / Bunnet",
                ],
                rows,
            )
        )
        rows = []
        for threads, variants in res["B"].items():
            merged = dict(variants)
            if bunnet and threads in bunnet.get("B", {}):
                merged["bunnet"] = bunnet["B"][threads]["bunnet"]
            for name in (
                "pymongo_sync",
                "bunnet",
                "beanie_run",
                "beanie_loop",
            ):
                if name in merged:
                    v = merged[name]
                    rows.append(
                        [
                            threads,
                            name,
                            ms(v["median_us"]),
                            ms(v["p95_us"]),
                            ms(v["p99_us"]),
                        ]
                    )
        out.append(
            "B1. Latency under that load, milliseconds\n\n"
            + table(["threads", "variant", "p50", "p95", "p99"], rows)
        )
    if "B2" in res:
        rows = []
        merged2 = dict(res["B2"])
        if bunnet and "B2" in bunnet:
            merged2["bunnet"] = bunnet["B2"]
        for name in ("pymongo_sync", "bunnet", "beanie_run"):
            if name not in merged2:
                continue
            for case in ("alone", "slow_cpu", "slow_wait"):
                v = merged2[name][case]
                rows.append(
                    [
                        name,
                        case,
                        f"{v['per_sec']:.0f}",
                        ms(v["median_us"]),
                        ms(v["p95_us"]),
                        ms(v["p99_us"]),
                    ]
                )
        out.append(
            "B2. 16 threads of find_one next to one slow neighbour "
            "(slow_cpu: 10000 documents in a loop; slow_wait: a 100 ms "
            "server-side wait in a loop), small calls only\n\n"
            + table(
                [
                    "variant",
                    "neighbour",
                    "calls/s",
                    "p50 ms",
                    "p95 ms",
                    "p99 ms",
                ],
                rows,
            )
        )
    if "C" in res:
        merged3 = dict(res["C"])
        if bunnet and "C" in bunnet:
            merged3["bunnet"] = bunnet["C"]["bunnet"]
        rows = []
        for name in (
            "pymongo_sync",
            "pymongo_async",
            "bunnet",
            "beanie_await",
            "beanie_run",
        ):
            if name in merged3:
                v = merged3[name]
                rows.append(
                    [
                        name,
                        ms(v["median_us"]),
                        f"{v['peak_kib'] / 1024:.1f}",
                    ]
                )
        out.append(
            "C. 10000 documents in one call: median milliseconds and peak "
            "Python memory in MiB\n\n"
            + table(["variant", "median ms", "peak MiB"], rows)
        )
    if "D" in res:
        d = res["D"]
        rows = [[k, f"{v:.2f}"] for k, v in d["cold"].items()]
        rows.append(["stop() ms", f"{d['stop_ms']:.2f}"])
        rows.append(["run() after stop() ms", f"{d['restart_ms']:.2f}"])
        for k, v in d.get("fork", {}).items():
            rows.append([f"fork: {k}", f"{v:.2f}"])
        if bunnet and "D" in bunnet:
            rows.append(
                [
                    "Bunnet connect and first query ms",
                    f"{bunnet['D']['first_call_ms']:.2f}",
                ]
            )
        out.append(
            "D. Start, stop and fork, median over fresh runs\n\n"
            + table(["what", "value"], rows)
        )
    if "E" in res:
        e = res["E"]
        rows = []
        for size, variants in e["batch"].items():
            for name, v in variants.items():
                rows.append([size, name, ms(v["median_us"])])
        out.append(
            "E1. N independent find_one calls: one by one with run(), one "
            "run(gather(...)), or gather inside a loop; median ms per "
            "batch\n\n" + table(["N", "variant", "ms per batch"], rows)
        )
        rows = [
            [name, us(v["median_us"]), us(v["p99_us"])]
            for name, v in e["timeout"].items()
        ]
        out.append(
            "E3. timeout= costs, microseconds\n\n"
            + table(["variant", "p50", "p99"], rows)
        )
        rows = [
            [name, us(v["median_us"]), us(v["p95_us"]), us(v["p99_us"])]
            for name, v in e["hop"].items()
        ]
        out.append(
            "E4. The hop itself, microseconds (event_hop is a lighter "
            "candidate)\n\n" + table(["variant", "p50", "p95", "p99"], rows)
        )
        if "eager" in e:
            rows = []
            for state in ("before", "after"):
                for op, v in e["eager"][state].items():
                    rows.append(
                        [state, op, us(v["median_us"]), us(v["p99_us"])]
                    )
            out.append(
                "E5. Eager tasks on the bridge loop, microseconds\n\n"
                + table(["eager", "operation", "p50", "p99"], rows)
            )
        rows = [
            [
                size,
                f"{v['per_sec']:.0f}",
                ms(v["p50_us"] if "p50_us" in v else v["median_us"]),
                ms(v["p99_us"]),
            ]
            for size, v in e["pool"].items()
        ]
        out.append(
            "E2. 64 threads of run(find_one), by maxPoolSize\n\n"
            + table(["maxPoolSize", "calls/s", "p50 ms", "p99 ms"], rows)
        )
    if "F" in res:
        rows = [
            [
                loops,
                f"{row['16']['per_sec']:.0f}",
                f"{row['64']['per_sec']:.0f}",
                ms(row["64"]["p99_us"]),
            ]
            for loops, row in res["F"].items()
        ]
        out.append(
            "F. Calls per second when the calls go to 1, 2 or 4 loops "
            "(round robin; each loop has its own client and model copy)\n\n"
            + table(
                ["loops", "16 threads", "64 threads", "p99 ms at 64"], rows
            )
        )
    return "\n\n".join(out) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json")
    parser.add_argument("--bunnet-json")
    parser.add_argument("--markdown")
    parser.add_argument("--only", default="A,B,B2,C,D,E,F")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--render", help="only render this JSON file")
    parser.add_argument("--child")
    args = parser.parse_args()
    if args.child == "cold":
        child_cold()
        return
    bunnet = (
        json.loads(Path(args.bunnet_json).read_text())
        if args.bunnet_json
        else None
    )
    if args.render:
        text = render(json.loads(Path(args.render).read_text()), bunnet)
        print(text)
        return
    try:
        bench = Bench(10 if args.quick else 1, 1.0 if args.quick else 4.0)
        wanted = args.only.split(",")
        try:
            for name, section in (
                ("A", bench.section_a),
                ("B", bench.section_b),
                ("B2", bench.section_b2),
                ("C", bench.section_c),
                ("D", bench.section_d),
                ("E", bench.section_e),
                ("F", bench.section_f),
            ):
                if name in wanted:
                    section()
        finally:
            bench.close()
    finally:
        common.drop_database()
    if args.json:
        Path(args.json).write_text(json.dumps(bench.results, indent=1))
    text = render(bench.results, bunnet)
    if args.markdown:
        Path(args.markdown).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()

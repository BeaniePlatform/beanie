"""
Benchmark of the query cache (#231).

Run it against local servers (the ports come from the environment):

    python scripts/bench_cache.py                # all profiles, markdown out
    python scripts/bench_cache.py --profile local --reps 50

Servers:   MongoDB on MONGO_PORT (required), Redis REDIS_PORT, Valkey
VALKEY_PORT, Memcached MEMCACHED_PORT. A server whose port is not given or
not reachable is skipped. The database is BENCH_DATABASE, by default a new
name for every run (bench_cache_<hex>) that is dropped at the end, a database named by
BENCH_DATABASE is left; the proxies of a delayed profile
listen on free ports.

Profiles add a one-way delay with a small TCP proxy in front of each server,
so the numbers show what a network does to the cache:

    local   no proxy, everything on localhost
    lan     cache servers 0.25 ms one way, MongoDB 0.25 ms one way
    remote  cache servers 0.25 ms one way, MongoDB 10 ms one way (an Atlas
            cluster in the same region is 10 to 40 ms round trip)

The output is a markdown table per profile: median milliseconds of one call.
"""

import argparse
import asyncio
import copy
import multiprocessing
import os
import socket
import statistics
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from typing import Annotated, Any

from bench_database import unique_database_name
from bson import DBRef
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, init_beanie
from beanie._odm.cache import LRUCache
from beanie.fields import Indexed, Link

NOT_GIVEN = 0  # the port of a server that was not given: nobody listens


def _port(variable: str, *, required: bool = False) -> int:
    value = os.environ.get(variable)
    if value is None:
        if required:
            raise SystemExit(
                f"{variable} is not set. Hint: export {variable}=<port of "
                "the server>"
            )
        return NOT_GIVEN
    return int(value)


def _free_port() -> int:
    """A port that nothing listens on now (the OS picks it)."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


MONGO_PORT = _port("MONGO_PORT", required=True)
GIVEN_DATABASE = os.environ.get("BENCH_DATABASE") or None
DATABASE = GIVEN_DATABASE or unique_database_name("bench_cache")
REDIS_PORT = _port("REDIS_PORT")
VALKEY_PORT = _port("VALKEY_PORT")
MEMCACHED_PORT = _port("MEMCACHED_PORT")
DOCS = 20000

PROFILES: dict[str, dict[str, float]] = {
    "local": {},
    "lan": {"mongo": 0.25, "cache": 0.25},
    "remote": {"mongo": 10.0, "cache": 0.25},
}


class Delayer:
    """A TCP proxy that holds every chunk for `delay_ms` before forwarding."""

    def __init__(self, target_port: int, listen_port: int, delay_ms: float):
        self.target_port = target_port
        self.listen_port = listen_port
        self.delay = delay_ms / 1000
        self.server: asyncio.Server | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._client, "127.0.0.1", self.listen_port
        )

    async def _client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(
                "127.0.0.1", self.target_port
            )
        except OSError:
            writer.close()
            await writer.wait_closed()
            return
        try:
            await asyncio.gather(
                self._pipe(reader, up_writer),
                self._pipe(up_reader, writer),
                return_exceptions=True,
            )
        finally:
            for end in (up_writer, writer):
                end.close()
                await end.wait_closed()

    async def _pipe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        queue: asyncio.Queue[tuple[float, bytes | None]] = asyncio.Queue()

        async def read() -> None:
            while True:
                data = await reader.read(65536)
                await queue.put(
                    (time.perf_counter() + self.delay, data or None)
                )
                if not data:
                    return

        async def write() -> None:
            while True:
                due, data = await queue.get()
                # asyncio.sleep rounds to a 15 ms tick on Windows, which is
                # far more than the delays here, so wait in small steps
                while time.perf_counter() < due:
                    await asyncio.sleep(0)
                if data is None:
                    writer.close()
                    await writer.wait_closed()
                    return
                writer.write(data)
                await writer.drain()

        await asyncio.gather(read(), write())


def serve_proxy(target_port: int, listen_port: int, delay_ms: float) -> None:
    """Entry point of a proxy process (its own event loop and core)."""

    async def run() -> None:
        proxy = Delayer(target_port, listen_port, delay_ms)
        await proxy.start()
        assert proxy.server is not None
        await proxy.server.serve_forever()

    asyncio.run(run())


async def reachable(port: int) -> bool:
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        return False
    writer.close()
    return True


async def median_ms(call: Callable[[], Awaitable[Any]], reps: int) -> float:
    await call()
    samples = []
    for _ in range(reps):
        start = time.perf_counter()
        await call()
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples)


def bind(
    run: Callable[[Any, int], Awaitable[Any]],
    model: Any,
    step: Iterator[int] | None = None,
) -> Callable[[], Awaitable[Any]]:
    """One argument-less call of `run`; with `step` every call is a new key."""

    async def call() -> Any:
        return await run(model, next(step) if step is not None else 0)

    return call


class Backends:
    """Cache backends for one profile, each with its own client."""

    def __init__(self, ports: dict[str, int]):
        self.ports = ports
        self.closers: list[Callable[[], Awaitable[None]]] = []

    async def build(self) -> dict[str, Any]:
        found: dict[str, Any] = {"none": None}
        found["lru"] = LRUCache(10_000, timedelta(hours=1))
        expiry = timedelta(hours=1)
        try:
            from redis.asyncio import Redis

            from beanie.cache.redis import RedisCache

            if await reachable(self.ports["redis"]):
                client = Redis.from_url(
                    f"redis://127.0.0.1:{self.ports['redis']}"
                )
                await client.flushdb()
                found["redis"] = RedisCache(
                    client, expiration_time=expiry, namespace="bench"
                )
                self.closers.append(found["redis"].close)
        except ImportError:
            pass
        try:
            from valkey.asyncio import Valkey

            from beanie.cache.valkey import ValkeyCache

            if await reachable(self.ports["valkey"]):
                vclient = Valkey.from_url(
                    f"redis://127.0.0.1:{self.ports['valkey']}"
                )
                await vclient.flushdb()
                found["valkey"] = ValkeyCache(
                    vclient, expiration_time=expiry, namespace="bench"
                )
                self.closers.append(found["valkey"].close)
        except ImportError:
            pass
        try:
            from aiomcache import Client

            from beanie.cache.memcached import MemcachedCache

            if await reachable(self.ports["memcached"]):
                mclient = Client("127.0.0.1", self.ports["memcached"])
                await mclient.flush_all()
                found["memcached"] = MemcachedCache(
                    mclient, expiration_time=expiry, namespace="bench"
                )
                self.closers.append(found["memcached"].close)
        except ImportError:
            pass
        return found

    async def close(self) -> None:
        for closer in self.closers:
            await closer()


def collection_of(name: str) -> str:
    """The collection of the model of one backend. Independent classes may
    not share a collection (#917), so each backend reads its own copy."""
    return f"bench_cache_items_{name}"


def parts_collection_of(name: str) -> str:
    """The collection of the linked documents of one backend."""
    return f"bench_cache_parts_{name}"


def make_part(name: str) -> Any:
    """The class that the items of one backend link to."""
    namespace: dict[str, Any] = {
        "__module__": __name__,
        "__annotations__": {"label": str},
        "__qualname__": f"Part_{name}",
        "Settings": type(
            "Settings",
            (),
            {
                "name": parts_collection_of(name),
                "__qualname__": f"Part_{name}.Settings",
            },
        ),
    }
    return type(f"Part_{name}", (Document,), namespace)


def make_model(name: str, backend: Any, part: Any = None) -> Any:
    """A document class over its own collection, with one cache backend; with
    `part` it also has a link to that class."""
    settings: dict[str, Any] = {"name": collection_of(name)}
    if backend is not None:
        settings["use_cache"] = True
        settings["cache_backend"] = backend
    annotations: dict[str, Any] = {
        "name": str,
        "n": Annotated[int, Indexed()],
        "tags": list[str],
    }
    if part is not None:
        annotations["part"] = Link[part] | None
    namespace: dict[str, Any] = {
        "__module__": __name__,
        "__annotations__": annotations,
        "tags": [],
        **({} if part is None else {"part": None}),
        "__qualname__": f"Item_{name}",
        "Settings": type(
            "Settings",
            (),
            {**settings, "__qualname__": f"Item_{name}.Settings"},
        ),
    }
    return type(f"Item_{name}", (Document,), namespace)


PARTS = 20


async def seed(db: AsyncDatabase, names: list[str], docs: int = DOCS) -> None:
    """The same documents in the collection of every backend, each linked to
    one of PARTS linked documents."""
    for name in names:
        parts = db[parts_collection_of(name)]
        await parts.drop()
        part_ids = [
            (await parts.insert_one({"label": f"p{i}"})).inserted_id
            for i in range(PARTS)
        ]
        collection = db[collection_of(name)]
        await collection.drop()
        await collection.insert_many(
            [
                {
                    "name": f"n{i}",
                    "n": i,
                    "tags": ["a", "b", "c"],
                    "part": DBRef(
                        parts_collection_of(name), part_ids[i % PARTS]
                    ),
                }
                for i in range(docs)
            ]
        )
        await collection.create_index("n")


GROUP = [{"$group": {"_id": {"$mod": ["$n", 10]}, "total": {"$sum": "$n"}}}]


def benchmark_cases() -> dict[str, Callable[[Any, int], Awaitable[Any]]]:
    """The calls that are timed. The extra filter only makes a new cache key
    (v), the result is the same."""
    return {
        "find_one": lambda m, v: m.find_one(m.n == 5, m.name != f"x{v}"),
        "find 100": lambda m, v: m.find(
            m.n < 100, m.name != f"x{v}"
        ).to_list(),
        "find 1000": lambda m, v: m.find(
            m.n < 1000, m.name != f"x{v}"
        ).to_list(),
        "find 100 with fetch_links": lambda m, v: m.find(
            m.n < 100, m.name != f"x{v}", fetch_links=True
        ).to_list(),
        "aggregate": lambda m, v: m.aggregate(
            [{"$match": {"name": {"$ne": f"x{v}"}}}, *GROUP]
        ).to_list(),
    }


async def run_profile(profile: str, reps: int) -> str:
    """The tables of one profile. A database that the script named itself is
    dropped at the end; one that BENCH_DATABASE named is never dropped."""
    try:
        return await _measure_profile(profile, reps)
    finally:
        if GIVEN_DATABASE is None:
            client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
                f"mongodb://127.0.0.1:{MONGO_PORT}"
            )
            try:
                await client.drop_database(DATABASE)
            finally:
                await client.close()


async def _measure_profile(profile: str, reps: int) -> str:
    delays = PROFILES[profile]
    real = {
        "mongo": MONGO_PORT,
        "redis": REDIS_PORT,
        "valkey": VALKEY_PORT,
        "memcached": MEMCACHED_PORT,
    }
    ports = dict(real)
    proxies: list[multiprocessing.Process] = []
    if delays:
        for server, port in real.items():
            if not await reachable(port):
                continue
            ms = delays["mongo"] if server == "mongo" else delays["cache"]
            listen = _free_port()
            proxy = multiprocessing.Process(
                target=serve_proxy, args=(port, listen, ms), daemon=True
            )
            proxy.start()
            proxies.append(proxy)
            while not await reachable(listen):
                await asyncio.sleep(0.05)
            ports[server] = listen

    backends = Backends(ports)
    built = await backends.build()

    seed_client: AsyncMongoClient = AsyncMongoClient(
        f"mongodb://127.0.0.1:{real['mongo']}"
    )
    await seed(seed_client[DATABASE], list(built))
    await seed_client.close()

    client: AsyncMongoClient = AsyncMongoClient(
        f"mongodb://127.0.0.1:{ports['mongo']}"
    )
    parts = {name: make_part(name) for name in built}
    models = {
        name: make_model(name, b, parts[name]) for name, b in built.items()
    }
    await init_beanie(
        database=client[DATABASE],
        document_models=[*parts.values(), *models.values()],
    )

    # a hit: the first call of median_ms fills the cache, the rest read it
    rows: list[tuple[str, dict[str, str]]] = []
    cases = benchmark_cases()
    for case, run in cases.items():
        cells = {}
        for name, model in models.items():
            ms = await median_ms(bind(run, model), reps)
            cells[name] = f"{ms:.2f}"
        rows.append((case, cells))

    # a miss: a new key on every call, so each call asks MongoDB and stores
    miss_rows: dict[str, dict[str, str]] = {}
    for case in ("find 100", "find 1000", "find 100 with fetch_links"):
        cells = {}
        for name, model in models.items():
            step = iter(range(1, 10_000_000))
            ms = await median_ms(bind(cases[case], model, step), reps)
            cells[name] = f"{ms:.2f}"
        miss_rows[case] = cells

    # parse and copy costs of 1000 documents, no network
    raw = (
        await client[DATABASE][collection_of("none")]
        .find({"n": {"$lt": 1000}})
        .to_list(None)
    )
    item = models["none"]
    parse = await median_ms(
        lambda: asyncio.sleep(0, [item.model_validate(d) for d in raw]), reps
    )
    parsed = [item.model_validate(d) for d in raw]
    dict_copy = await median_ms(
        lambda: asyncio.sleep(0, copy.deepcopy(raw)), reps
    )
    model_copy = await median_ms(
        lambda: asyncio.sleep(0, [m.model_copy(deep=True) for m in parsed]),
        reps,
    )

    await backends.close()
    await client.close()
    for proxy in proxies:
        proxy.terminate()
        proxy.join()

    names = list(models)
    head = "| call | " + " | ".join(names) + " |"
    sep = "|---|" + "---|" * len(names)
    out = [f"### {profile}", "", "Cache hit, median ms.", "", head, sep]
    for case, cells in rows:
        out.append(f"| {case} | " + " | ".join(cells[n] for n in names) + " |")
    out += ["", "Miss plus store, median ms.", "", head, sep]
    for case, cells in miss_rows.items():
        out.append(f"| {case} | " + " | ".join(cells[n] for n in names) + " |")
    out += [
        "",
        f"1000 documents, no network: parse {parse:.2f} ms, deep copy of "
        f"the dicts {dict_copy:.2f} ms, deep copy of the models "
        f"{model_copy:.2f} ms.",
        "",
    ]
    return "\n".join(out)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=[*PROFILES, "all"], default="all")
    parser.add_argument("--reps", type=int, default=30)
    args = parser.parse_args()
    names = list(PROFILES) if args.profile == "all" else [args.profile]
    for name in names:
        print(await run_profile(name, args.reps), flush=True)


if __name__ == "__main__":
    asyncio.run(main())

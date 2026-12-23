"""The cache benchmark (#231): the delay proxy adds the delay it promises and
a run prints its tables. The numbers themselves are read by people, not
tested. The script runs in child processes: it reads its ports and its
database name from the environment (BENCH_DATABASE, MONGO_PORT)."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import pymongo
import pytest

from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, run_python, run_python_json
from tests.support.servers import http_server

BENCH = """
import asyncio, json, os, sys, uuid
sys.path.insert(0, "scripts")
import bench_cache as bench

{body}
"""


def child_env(**extra: str) -> dict[str, str]:
    """The environment of a child: the server of the tests (its port is the
    port of MONGODB_DSN, which the script reads as MONGO_PORT) and, to make a
    stream that nobody closed loud, warnings about it as errors."""
    port = urlsplit(server_dsn()).port
    return {
        **os.environ,
        "MONGO_PORT": str(port),
        "PYTHONWARNINGS": "error::ResourceWarning",
        "PYTHONASYNCIODEBUG": "1",
        **extra,
    }


def run_bench(body: str, **extra: str) -> object:
    """`body` runs in a child process that imports the script."""
    return run_python_json(
        BENCH.format(body=body),
        cwd=REPOSITORY,
        env=child_env(**extra),
        isolated=False,
        timeout=300,
    )


@pytest.fixture
async def database() -> AsyncIterator[str]:
    """The name of a database for the benchmark of one test, dropped after."""
    name = unique_database_name("bench")
    yield name
    async with pymongo.AsyncMongoClient[dict[str, Any]](
        server_dsn()
    ) as client:
        await client.drop_database(name)


PROXY = """
import asyncio, gc, json, os, sys, time
sys.path.insert(0, "scripts")
import bench_cache as bench


async def round_trip(port):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    start = time.perf_counter()
    writer.write(b"GET / HTTP/1.1\\r\\n\\r\\n")
    await writer.drain()
    await reader.readuntil(b"\\r\\n\\r\\n")
    elapsed = (time.perf_counter() - start) * 1000
    writer.close()
    await writer.wait_closed()
    return elapsed


async def main():
    target = int(os.environ["TARGET_PORT"])
    proxy = bench.Delayer(target, 0, 5.0)
    await proxy.start()
    listen = proxy.server.sockets[0].getsockname()[1]
    try:
        direct = await round_trip(target)
        delayed = await round_trip(listen)
    finally:
        proxy.server.close()
        await proxy.server.wait_closed()
    return {"direct": direct, "delayed": delayed}


result = asyncio.run(main())
gc.collect()
print(json.dumps(result))
"""


async def test_the_proxy_holds_each_direction_for_the_delay():
    async with http_server(lambda request: (200, {"ok": True})) as base:
        done = await asyncio.to_thread(
            run_python,
            PROXY,
            cwd=REPOSITORY,
            env=child_env(TARGET_PORT=str(urlsplit(base).port)),
            isolated=False,
            timeout=120,
        )
    assert done.returncode == 0, done.stderr
    # BEANI-2175: a stream that is closed but not awaited is reported by its
    # `__del__` when the collector frees it. The child runs with warnings
    # about it as errors and collects at its end: its stderr stays empty.
    assert done.stderr == ""
    seen = json.loads(done.stdout)
    assert seen["direct"] < 5
    assert 10 <= seen["delayed"] < 60


def test_a_run_prints_the_hit_and_miss_tables(database):
    out = run_bench(
        """
bench.DOCS = 300
print(json.dumps(asyncio.run(bench.run_profile("local", 1))))
""",
        BENCH_DATABASE=database,
    )
    assert isinstance(out, str)
    assert "### local" in out
    assert "Cache hit" in out
    assert "Miss plus store" in out
    assert "| find_one |" in out
    assert "| aggregate |" in out
    assert "| find 100 with fetch_links |" in out
    assert "deep copy of the models" in out


def test_each_backend_model_has_its_own_collection():
    # two independent classes on one collection are refused by init_beanie
    # (#917, #920), so the models of the benchmark never share one
    found = run_bench(
        """
names = ["none", "lru", "redis"]
print(json.dumps({
    name: [bench.make_model(name, None).Settings.name, bench.collection_of(name)]
    for name in names
}))
"""
    )
    assert isinstance(found, dict)
    assert len({made for made, _ in found.values()}) == len(found)
    assert all(made == wanted for made, wanted in found.values())


def test_the_fetch_links_case_loads_the_linked_documents():
    found = run_bench(
        """
from tests.support.database import init

NAME = "links_" + uuid.uuid4().hex[:10]


async def main():
    part = bench.make_part(NAME)
    item = bench.make_model(NAME, None, part)
    async with init(part, item) as thrown:
        await bench.seed(thrown.database, [NAME], docs=30)
        found = await bench.benchmark_cases()["find 100 with fetch_links"](
            item, 1
        )
        plain = await bench.benchmark_cases()["find 100"](item, 1)
        return {
            "linked": len(found),
            "all_parts": all(isinstance(r.part, part) for r in found),
            "plain_parts": any(isinstance(r.part, part) for r in plain),
        }


print(json.dumps(asyncio.run(main())))
"""
    )
    assert found == {"linked": 30, "all_parts": True, "plain_parts": False}


RUN_THEN_LIST = """
bench.DOCS = 300
asyncio.run(bench.run_profile("local", 1))


async def listing():
    client = bench.AsyncMongoClient(os.environ["MONGODB_DSN"])
    try:
        return await client.list_database_names()
    finally:
        await client.close()


print(json.dumps({"name": bench.DATABASE, "databases": asyncio.run(listing())}))
"""


def test_a_run_with_a_generated_database_name_drops_it_at_the_end():
    found = run_bench(RUN_THEN_LIST, BENCH_DATABASE="")
    try:
        assert isinstance(found, dict)
        assert found["name"].startswith("bench_cache_")
        assert found["name"] not in found["databases"]
    finally:
        # red: the script leaves the database, so the test removes it
        if isinstance(found, dict):
            with pymongo.MongoClient(server_dsn()) as client:
                client.drop_database(found["name"])


def test_a_run_never_drops_a_database_that_the_user_named(database):
    # A guard: it passes on the code before the fix too (nothing dropped a
    # named database) and keeps it so when the generated one is dropped.
    found = run_bench(RUN_THEN_LIST, BENCH_DATABASE=database)
    assert isinstance(found, dict)
    assert found["name"] == database
    assert database in found["databases"]

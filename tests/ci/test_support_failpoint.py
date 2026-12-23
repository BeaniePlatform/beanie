"""tests/support/failpoint.py: a server side failure on purpose, only for the
client that asked, off again when the block ends. Needs a server started with
enableTestCommands=1; the helper skips with a reason without it
(BEANIE_REQUIRE_FAILPOINTS=1 fails)."""

import asyncio
import contextvars

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from tests.support.database import scratch_database, server_dsn
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.process import REPOSITORY, run_python_json

pytestmark = pytest.mark.unit

FAIL_INSERT = {"failCommands": ["insert"], "errorCode": 2}


async def test_a_failpoint_makes_a_real_write_fail_and_is_off_afterwards():
    async with (
        AsyncMongoClient(server_dsn(), appName=unique_app_name()) as client,
        scratch_database("failpoint") as database,
    ):
        things = client[database.name]["things"]
        async with failpoint(client, data=FAIL_INSERT):
            with pytest.raises(OperationFailure) as raised:
                await things.insert_one({"kind": "probe"})
            assert raised.value.code == 2
        await things.insert_one({"kind": "probe"})
        assert await things.count_documents({}) == 1


async def test_a_failpoint_fails_only_the_commands_of_its_own_client():
    async with (
        AsyncMongoClient(server_dsn(), appName=unique_app_name()) as client,
        AsyncMongoClient(server_dsn(), appName=unique_app_name()) as other,
        scratch_database("failpoint") as database,
        failpoint(client, data=FAIL_INSERT),
    ):
        await other[database.name]["things"].insert_one({"kind": "probe"})
        with pytest.raises(OperationFailure):
            await client[database.name]["things"].insert_one({"kind": "x"})


async def test_a_client_without_a_name_is_refused_with_a_hint():
    async with AsyncMongoClient(server_dsn()) as client:
        with pytest.raises(ValueError, match="appName"):
            async with failpoint(client, data=FAIL_INSERT):
                pass


def test_every_app_name_is_new():
    assert len({unique_app_name() for _ in range(20)}) == 20


CHILD = """
import asyncio, json, time
from pymongo import AsyncMongoClient
from tests.support.database import server_dsn
from tests.support.failpoint import failpoint, unique_app_name

HOLD = {hold}


async def main():
    async with AsyncMongoClient(server_dsn(), appName=unique_app_name()) as c:
        started = time.time()
        async with failpoint(c, data={{"failCommands": ["ping"], "errorCode": 2}}):
            entered = time.time()
            await asyncio.sleep(HOLD)
            failed = False
            try:
                await c.admin.command("ping")
            except Exception:
                failed = True
            left = time.time()
    return {{"started": started, "entered": entered, "left": left, "failed": failed}}


print(json.dumps(asyncio.run(main())))
"""


async def test_two_users_of_the_failpoint_run_one_after_the_other():
    async def child(hold: float) -> dict[str, float]:
        found = await asyncio.to_thread(
            run_python_json,
            CHILD.format(hold=hold),
            cwd=REPOSITORY,
            isolated=False,
        )
        assert isinstance(found, dict)
        return found

    first, second = await asyncio.gather(child(1.5), child(1.5))
    # each one saw its own failpoint through to the end of its block ...
    assert first["failed"]
    assert second["failed"]
    # ... and the blocks did not overlap: one failpoint is global on the server
    early, late = sorted((first, second), key=lambda one: one["entered"])
    assert late["entered"] >= early["left"] - 0.05


async def test_a_nested_failpoint_is_refused_with_a_hint_not_a_deadlock():
    async with (
        AsyncMongoClient(server_dsn(), appName=unique_app_name()) as client,
        failpoint(client, data=FAIL_INSERT),
    ):
        with pytest.raises(RuntimeError, match="nested"):
            async with failpoint(client, data=FAIL_INSERT):
                pass


async def test_the_lock_is_free_again_after_an_exception_in_the_block():
    async with (
        AsyncMongoClient(server_dsn(), appName=unique_app_name()) as client,
        scratch_database("failpoint") as database,
    ):
        with pytest.raises(KeyError):
            async with failpoint(client, data=FAIL_INSERT):
                raise KeyError("boom")
        async with failpoint(client, data=FAIL_INSERT):
            with pytest.raises(OperationFailure):
                await client[database.name]["things"].insert_one({"a": 1})


async def test_a_lock_that_stays_taken_ends_with_a_hint(monkeypatch):
    monkeypatch.setenv("BEANIE_FAILPOINT_LOCK_SECONDS", "1")
    async with (
        AsyncMongoClient(server_dsn(), appName=unique_app_name()) as holder,
        AsyncMongoClient(server_dsn(), appName=unique_app_name()) as waiter,
        failpoint(holder, data=FAIL_INSERT),
    ):
        # a second task in the same process, outside the holder's context
        async def other() -> None:
            async with failpoint(waiter, data=FAIL_INSERT):
                pass

        with pytest.raises(TimeoutError, match="lock"):
            await asyncio.create_task(other(), context=contextvars.Context())

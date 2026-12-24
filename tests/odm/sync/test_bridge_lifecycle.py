"""Lifecycle, thread safety, fork handling, and atexit shutdown for beanie.sync."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import warnings

import pytest

from beanie.exceptions import SyncBridgeError
from beanie.sync import _bridge, run, stop
from beanie.sync._bridge import Bridge

pytestmark = pytest.mark.feature


@pytest.fixture
def bridge():
    instance = Bridge("test-bridge-loop")
    yield instance
    instance.stop()


async def where() -> str:
    await asyncio.sleep(0)
    return threading.current_thread().name


async def boom() -> None:
    await asyncio.sleep(0)
    raise KeyError("nope")


def test_the_loop_starts_at_the_first_run(bridge):
    assert bridge.loop is None
    assert bridge.run(where()) == "test-bridge-loop"
    assert bridge.loop is not None


def test_all_calls_share_one_loop(bridge):
    async def current() -> int:
        await asyncio.sleep(0)
        return id(asyncio.get_running_loop())

    assert bridge.run(current()) == bridge.run(current())


def test_stop_closes_the_loop_and_the_next_run_starts_a_new_one(bridge):
    bridge.run(where())
    first = bridge.loop
    assert first is not None
    bridge.stop()
    assert first.is_closed()
    assert bridge.loop is None
    assert bridge.run(where()) == "test-bridge-loop"
    assert bridge.loop is not first


def test_stop_without_a_loop_does_nothing(bridge):
    bridge.stop()
    bridge.stop()
    assert bridge.loop is None


def test_stop_of_an_idle_bridge_still_works_and_it_starts_again():
    instance = Bridge("idle-stop")
    try:
        assert instance.run(where()) == "idle-stop"
        instance.stop()
        instance.stop()
        assert instance.run(where()) == "idle-stop"
    finally:
        instance.stop()


def test_stop_finishes_async_generators(bridge):
    closed: list[bool] = []

    async def numbers():
        try:
            await asyncio.sleep(0)
            yield 1
            yield 2
        finally:
            closed.append(True)

    async def take_one():
        agen = numbers()
        await agen.__anext__()
        return agen

    keep = bridge.run(take_one())
    bridge.stop()
    assert closed == [True]
    del keep


def test_an_error_of_the_coroutine_comes_out_as_it_is(bridge):
    with pytest.raises(KeyError, match="nope"):
        bridge.run(boom())


def test_many_threads_share_the_bridge(bridge):
    results: list[tuple[int, int]] = []
    ready = threading.Barrier(8)

    def work(value: int) -> None:
        async def double() -> tuple[int, int]:
            await asyncio.sleep(0)
            return value * 2, id(asyncio.get_running_loop())

        ready.wait()
        results.append(bridge.run(double()))

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(val for val, _ in results) == [n * 2 for n in range(8)]
    assert {loop_id for _, loop_id in results} == {id(bridge.loop)}


def test_the_public_functions_use_one_default_bridge():
    try:
        assert run(where()) == "beanie-sync-loop"
        stop()
        assert run(where()) == "beanie-sync-loop"
    finally:
        stop()


def test_forgetting_the_parent_loop(bridge):
    bridge.run(where())
    parent_loop = bridge.loop
    inherited = bridge.forget()
    assert inherited is not None
    try:
        assert bridge.loop is None
        assert bridge.run(where()) == "test-bridge-loop"
        assert bridge.loop is not parent_loop
    finally:
        loop, thread = inherited
        loop.call_soon_threadsafe(loop.stop)
        thread.join()


def test_the_after_fork_hook_drops_the_loop_of_the_parent():
    run(where())
    parent = _bridge.default.loop
    assert parent is not None
    before = len(_bridge._inherited)
    try:
        _bridge._after_fork()
        assert _bridge.default.loop is None
        assert len(_bridge._inherited) == before + 1
        kept_loop, _ = _bridge._inherited[-1]
        assert kept_loop is parent
        assert run(where()) == "beanie-sync-loop"
        assert _bridge.default.loop is not parent
    finally:
        stop()
        loop, thread = _bridge._inherited.pop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join()


def test_the_after_fork_hook_without_a_loop_keeps_nothing():
    stop()
    before = list(_bridge._inherited)
    _bridge._after_fork()
    assert _bridge._inherited == before
    assert _bridge.default.loop is None


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_a_forked_child_starts_its_own_loop():
    run(where())
    parent_loop = id(_bridge.default.loop)
    read_fd, write_fd = os.pipe()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r".*multi-threaded.*use of fork.*",
            category=DeprecationWarning,
        )
        pid = os.fork()
    if pid == 0:
        try:
            os.close(read_fd)
            name = run(where())
            same = id(_bridge.default.loop) == parent_loop
            os.write(write_fd, json.dumps([name, same]).encode())
        finally:
            os._exit(0)
    os.close(write_fd)
    data = os.read(read_fd, 100)
    os.close(read_fd)
    os.waitpid(pid, 0)
    stop()
    name, same = json.loads(data)
    assert name == "beanie-sync-loop"
    assert same is False


def test_the_loop_is_stopped_at_exit():
    code = (
        "from beanie.sync import run\n"
        "async def work():\n"
        "    try:\n"
        "        yield 1\n"
        "        yield 2\n"
        "    finally:\n"
        "        print('closed')\n"
        "async def take():\n"
        "    gen = work()\n"
        "    await gen.__anext__()\n"
        "    return gen\n"
        "keep = run(take())\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert out.stdout.strip() == "closed"


def test_a_stop_from_another_thread_ends_the_call_that_waits():
    instance = Bridge("stop-while-running")
    started_running = threading.Event()
    outcome: list[BaseException] = []

    async def wait_until_stopped() -> None:
        started_running.set()
        await asyncio.sleep(5)

    def waiter() -> None:
        try:
            instance.run(wait_until_stopped())
        except BaseException as error:
            outcome.append(error)

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    assert started_running.wait(timeout=3)
    started = time.monotonic()
    instance.stop()
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert time.monotonic() - started < 2
    assert len(outcome) == 1
    assert isinstance(outcome[0], SyncBridgeError)
    assert "stopped while run() was running" in str(outcome[0])
    assert "stop()" in outcome[0].beanie_hint
    assert "no other thread" in outcome[0].beanie_hint

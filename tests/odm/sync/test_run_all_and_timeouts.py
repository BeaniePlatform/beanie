"""Concurrent run_all execution, error cancellation, and timeouts for beanie.sync."""

import asyncio
import threading
import time
from typing import Any

import pytest

from beanie.exceptions import BeanieError, SyncBridgeError, SyncTimeoutError
from beanie.sync import run, run_all, stop
from beanie.sync._bridge import Bridge

pytestmark = pytest.mark.unit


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


async def slow() -> None:
    await asyncio.sleep(30)


async def value(result: object, delay: float = 0.0) -> object:
    await asyncio.sleep(delay)
    return result


def test_a_timeout_is_a_beanie_error_and_a_timeout_error_with_a_hint(bridge):
    with pytest.raises(SyncTimeoutError) as raised:
        bridge.run(slow(), timeout=0.1)
    assert isinstance(raised.value, TimeoutError)
    assert isinstance(raised.value, SyncBridgeError)
    assert isinstance(raised.value, BeanieError)
    assert "0.1 seconds" in str(raised.value)
    assert "timeout=" in raised.value.beanie_hint


def test_timeout_cancels_the_coroutine_and_keeps_the_loop_usable(bridge):
    cancelled = threading.Event()

    async def track_cancel() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with pytest.raises(SyncTimeoutError, match=r"0\.1 seconds"):
        bridge.run(track_cancel(), timeout=0.1)
    assert cancelled.wait(timeout=2)
    assert bridge.run(where()) == "test-bridge-loop"


def test_a_timeout_error_of_the_coroutine_is_not_rewritten(bridge):
    async def times_out() -> None:
        await asyncio.sleep(0)
        raise TimeoutError("from inside")

    with pytest.raises(TimeoutError, match="from inside") as raised:
        bridge.run(times_out(), timeout=5)
    assert type(raised.value) is TimeoutError


def test_run_all_returns_the_results_in_the_order_given(bridge):
    results = bridge.run_all(
        [value("slow", 0.05), value("fast"), value("middle", 0.01)]
    )
    assert results == ["slow", "fast", "middle"]


def test_run_all_with_no_calls_returns_an_empty_list(bridge):
    assert bridge.run_all([]) == []


def test_run_all_runs_the_calls_together_on_the_bridge_loop(bridge):
    started = time.monotonic()
    assert bridge.run_all([value(n, 0.2) for n in range(10)]) == list(
        range(10)
    )
    assert time.monotonic() - started < 1.0


def test_run_all_raises_the_first_error_and_cancels_the_others(bridge):
    cancelled: list[bool] = []

    async def long_call() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    with pytest.raises(KeyError, match="nope"):
        bridge.run_all([long_call(), boom(), long_call()])
    assert cancelled == [True, True]
    assert bridge.run(where()) == "test-bridge-loop"


def test_run_all_timeout_cancels_all_the_calls(bridge):
    cancelled = 0
    done = threading.Event()

    async def tracked_slow() -> None:
        nonlocal cancelled
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled += 1
            if cancelled == 2:
                done.set()
            raise

    with pytest.raises(SyncTimeoutError, match=r"0\.1 seconds") as raised:
        bridge.run_all([tracked_slow(), tracked_slow()], timeout=0.1)
    assert isinstance(raised.value, TimeoutError)
    assert "timeout=" in raised.value.beanie_hint
    assert done.wait(timeout=2)
    assert cancelled == 2
    assert bridge.run(where()) == "test-bridge-loop"


def test_the_public_run_all_uses_the_default_bridge():
    try:
        assert run_all(value(1), value(2)) == [1, 2]
        assert run_all() == []
    finally:
        stop()


def test_public_run_forwards_timeout():
    try:
        with pytest.raises(SyncTimeoutError) as raised:
            run(slow(), timeout=0.1)
        assert isinstance(raised.value, TimeoutError)
        assert "0.1 seconds" in str(raised.value)
        assert "timeout=" in raised.value.beanie_hint
    finally:
        stop()


def test_public_run_all_forwards_timeout():
    try:
        with pytest.raises(SyncTimeoutError) as raised:
            run_all(slow(), timeout=0.1)
        assert isinstance(raised.value, TimeoutError)
        assert "0.1 seconds" in str(raised.value)
        assert "timeout=" in raised.value.beanie_hint
    finally:
        stop()


def test_invalid_timeout_never_starts_or_leaks_background_task(bridge):
    started = threading.Event()

    async def probe() -> int:
        started.set()
        await asyncio.sleep(30)
        return 1

    bad_timeout: Any = "2"
    with pytest.raises(SyncBridgeError) as caught:
        bridge.run(probe(), timeout=bad_timeout)
    assert type(caught.value) is SyncBridgeError
    assert "timeout" in str(caught.value)
    assert "timeout" in caught.value.beanie_hint
    assert not started.is_set()
    assert bridge.loop is None
    assert bridge.run(value(7)) == 7


def test_zero_timeout_is_accepted_as_valid_non_negative_number(bridge):
    with pytest.raises(SyncTimeoutError) as raised:
        bridge.run(slow(), timeout=0)
    assert isinstance(raised.value, TimeoutError)
    assert "0 seconds" in str(raised.value)
    assert "timeout=" in raised.value.beanie_hint

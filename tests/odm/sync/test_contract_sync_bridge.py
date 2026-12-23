"""Contract tests for beanie.sync public surface, error hierarchy, and refusals."""

import asyncio
import gc
import math
import threading
import warnings
from typing import Any

import pytest

import beanie.sync
from beanie.exceptions import BeanieError, SyncBridgeError, SyncTimeoutError
from beanie.sync import run, run_all, stop
from beanie.sync._bridge import Bridge

pytestmark = pytest.mark.contract


class UnendedQuery:
    """Plain non-awaitable stand-in for an unended query object."""


@pytest.fixture
def bridge():
    instance = Bridge("contract-bridge-loop")
    yield instance
    instance.stop()


async def noop() -> int:
    await asyncio.sleep(0)
    return 1


def test_public_module_exports_run_run_all_and_stop():
    assert beanie.sync.__all__ == ["run", "run_all", "stop"]
    for name in beanie.sync.__all__:
        assert callable(getattr(beanie.sync, name))


def test_sync_bridge_error_inherits_beanie_error_and_runtime_error():
    assert issubclass(SyncBridgeError, BeanieError)
    assert issubclass(SyncBridgeError, RuntimeError)
    assert SyncBridgeError.beanie_code == "sync_bridge"


def test_sync_timeout_error_inherits_sync_bridge_error_and_timeout_error():
    assert issubclass(SyncTimeoutError, SyncBridgeError)
    assert issubclass(SyncTimeoutError, BeanieError)
    assert issubclass(SyncTimeoutError, TimeoutError)
    assert SyncTimeoutError.beanie_code == "sync_timeout"


def test_run_refuses_non_awaitable_value_with_hint():
    bad_value: Any = 42
    with pytest.raises(SyncBridgeError) as caught:
        run(bad_value)
    assert isinstance(caught.value, BeanieError)
    assert "run()" in str(caught.value)
    assert "int" in str(caught.value)
    assert "to_list" in caught.value.beanie_hint


def test_run_refuses_non_awaitable_object_naming_its_type():
    query: Any = UnendedQuery()
    with pytest.raises(SyncBridgeError) as caught:
        run(query)
    assert "UnendedQuery" in str(caught.value)
    assert "to_list" in caught.value.beanie_hint


def test_run_all_refuses_non_awaitable_names_argument_and_closes_coroutines():
    done: list[int] = []

    async def side_effect() -> None:
        await asyncio.sleep(0)
        done.append(1)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        first = side_effect()
        third = side_effect()
        with pytest.raises(SyncBridgeError) as caught:
            run_all(first, 42, third)
        assert "argument 2" in str(caught.value)
        assert "run_all()" in str(caught.value)
        assert "int" in str(caught.value)
        assert "to_list" in caught.value.beanie_hint
        assert first.cr_frame is None
        assert third.cr_frame is None
        del first, third
        gc.collect()
    assert done == []


async def test_run_inside_an_event_loop_is_an_error_and_closes_coroutine(
    bridge,
):
    await asyncio.sleep(0)
    coro = noop()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(SyncBridgeError, match="async code") as caught:
            bridge.run(coro)
        assert "await" in caught.value.beanie_hint
        assert coro.cr_frame is None
        del coro
        gc.collect()


async def test_run_all_inside_an_event_loop_is_an_error_and_closes_coroutines(
    bridge,
):
    await asyncio.sleep(0)
    first, second = noop(), noop()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(
            SyncBridgeError, match=r"run_all.*async code"
        ) as caught:
            bridge.run_all([first, second])
        assert "await" in caught.value.beanie_hint
        assert first.cr_frame is None
        assert second.cr_frame is None
        del first, second
        gc.collect()


def test_run_on_the_bridge_loop_is_an_error_with_hint(bridge):
    async def inner() -> tuple[str, str]:
        await asyncio.sleep(0)
        coro = noop()
        try:
            bridge.run(coro)
        except SyncBridgeError as error:
            assert coro.cr_frame is None
            return str(error), error.beanie_hint
        raise AssertionError("expected SyncBridgeError")

    message, hint = bridge.run(inner())
    assert "bridge loop" in message
    assert "run()" in message
    assert "await" in hint


def test_run_all_on_the_bridge_loop_is_an_error_with_hint(bridge):
    async def inner() -> tuple[str, str]:
        await asyncio.sleep(0)
        coro = noop()
        try:
            bridge.run_all([coro])
        except SyncBridgeError as error:
            assert coro.cr_frame is None
            return str(error), error.beanie_hint
        raise AssertionError("expected SyncBridgeError")

    message, hint = bridge.run(inner())
    assert "bridge loop" in message
    assert "run_all" in message
    assert "await" in hint


def test_stop_on_the_bridge_loop_is_an_error_with_hint(bridge):
    async def inner() -> tuple[str, str]:
        await asyncio.sleep(0)
        try:
            bridge.stop()
        except SyncBridgeError as error:
            return str(error), error.beanie_hint
        raise AssertionError("expected SyncBridgeError")

    message, hint = bridge.run(inner())
    assert "bridge loop" in message
    assert "stop()" in message
    assert "outside its own loop thread" in hint
    assert bridge.run(noop()) == 1


async def test_stop_inside_an_event_loop_is_an_error_when_idle():
    await asyncio.sleep(0)
    instance = Bridge("idle-async-stop")
    assert instance.loop is None
    with pytest.raises(SyncBridgeError) as caught:
        instance.stop()
    assert isinstance(caught.value, BeanieError)
    assert "stop()" in str(caught.value)
    assert "event loop" in str(caught.value) or "async code" in str(
        caught.value
    )
    assert caught.value.beanie_hint
    assert "event loop" in caught.value.beanie_hint or (
        "sync" in caught.value.beanie_hint
    )


async def test_stop_inside_an_event_loop_is_an_error_when_running_and_keeps_bridge_alive():
    await asyncio.sleep(0)
    instance = Bridge("running-async-stop")
    started: list[int] = []
    after: list[int] = []

    def _run_on_thread(sink: list[int]) -> None:
        sink.append(instance.run(noop()))

    t1 = threading.Thread(target=_run_on_thread, args=(started,))
    t1.start()
    t1.join(timeout=5)
    assert started == [1]
    loop_before = instance.loop
    assert loop_before is not None

    try:
        with pytest.raises(SyncBridgeError) as caught:
            instance.stop()
        assert isinstance(caught.value, BeanieError)
        assert "stop()" in str(caught.value)
        assert "event loop" in str(caught.value) or "async code" in str(
            caught.value
        )
        assert "event loop" in (caught.value.beanie_hint or "") or (
            "sync" in (caught.value.beanie_hint or "")
        )
        assert instance.loop is loop_before
        assert not loop_before.is_closed()

        t2 = threading.Thread(target=_run_on_thread, args=(after,))
        t2.start()
        t2.join(timeout=5)
        assert after == [1]
    finally:
        stopper = threading.Thread(target=instance.stop)
        stopper.start()
        stopper.join(timeout=5)


async def test_public_stop_inside_an_event_loop_is_an_error_with_hint():
    await asyncio.sleep(0)
    with pytest.raises(SyncBridgeError) as caught:
        stop()
    assert isinstance(caught.value, BeanieError)
    assert "stop()" in str(caught.value)
    assert "event loop" in str(caught.value) or "async code" in str(
        caught.value
    )
    assert "event loop" in (caught.value.beanie_hint or "") or (
        "sync" in (caught.value.beanie_hint or "")
    )


async def test_refusal_leaves_non_coroutine_awaitables_pending(bridge):
    await asyncio.sleep(0)
    future = asyncio.get_running_loop().create_future()
    with pytest.raises(SyncBridgeError, match="async code"):
        bridge.run(future)
    try:
        assert not future.done()
        assert not future.cancelled()
    finally:
        future.cancel()


async def test_run_all_refusal_closes_coroutines_and_leaves_futures_pending(
    bridge,
):
    await asyncio.sleep(0)
    future = asyncio.get_running_loop().create_future()
    coro = noop()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(SyncBridgeError, match="async code"):
            bridge.run_all([coro, future])
    try:
        assert not future.done()
        assert not future.cancelled()
        assert coro.cr_frame is None
    finally:
        future.cancel()


def test_public_run_and_run_all_succeed_with_awaitables():
    try:
        assert run_all(noop(), noop()) == [1, 1]
        assert run(noop()) == 1
    finally:
        stop()


@pytest.mark.parametrize(
    "bad_timeout",
    ["2", True, False, -1, -0.1, math.nan, math.inf, -math.inf],
)
def test_run_refuses_invalid_timeout_with_hint_and_closes_coroutine(
    bridge, bad_timeout: Any
):
    assert bridge.loop is None
    coro = noop()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(SyncBridgeError) as caught:
            bridge.run(coro, timeout=bad_timeout)
        assert type(caught.value) is SyncBridgeError
        assert isinstance(caught.value, BeanieError)
        assert "timeout" in str(caught.value)
        assert "timeout" in caught.value.beanie_hint
        assert coro.cr_frame is None
        assert bridge.loop is None
        del coro
        gc.collect()


@pytest.mark.parametrize(
    "bad_timeout",
    ["2", True, False, -1, -0.1, math.nan, math.inf, -math.inf],
)
def test_run_all_refuses_invalid_timeout_with_hint_and_closes_coroutines(
    bridge, bad_timeout: Any
):
    assert bridge.loop is None
    first, second = noop(), noop()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(SyncBridgeError) as caught:
            bridge.run_all([first, second], timeout=bad_timeout)
        assert type(caught.value) is SyncBridgeError
        assert isinstance(caught.value, BeanieError)
        assert "timeout" in str(caught.value)
        assert "timeout" in caught.value.beanie_hint
        assert first.cr_frame is None
        assert second.cr_frame is None
        assert bridge.loop is None
        del first, second
        gc.collect()

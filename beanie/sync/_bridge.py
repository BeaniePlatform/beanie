"""
One event loop in a background thread, and a `run()` that sends a coroutine
there and waits for the answer. See docs/batteries/other-queues.md.

pymongo's async client belongs to the event loop where it is first used.
Sync code (a Celery task, a command) has no loop that lives long enough, and
`asyncio.run()` makes a new one every call. The bridge keeps one loop for the
whole life of the process, so every call shares one client and one pool.
"""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import inspect
import logging
import math
import os
import threading
from collections.abc import Awaitable, Coroutine, Sequence
from typing import Any, TypeVar

from beanie.exceptions import SyncBridgeError, SyncTimeoutError

T = TypeVar("T")
logger = logging.getLogger(__name__)

LOOP_THREAD = "beanie-sync-loop"

IN_ASYNC_CODE = (
    "{name}() was called from async code, where it would block the event "
    "loop. Use 'await ...' here."
)
ON_BRIDGE_LOOP = (
    "{name}() was called on the bridge loop itself, where it would wait for "
    "itself forever. Use 'await ...' here."
)


def running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def discard(awaitable: Awaitable[Any]) -> None:
    """Close a coroutine that will not run, so Python does not warn."""
    if inspect.iscoroutine(awaitable):
        awaitable.close()


def _discard_all(
    job: Coroutine[Any, Any, Any], awaitables: Sequence[Awaitable[Any]]
) -> None:
    job.close()
    for awaitable in awaitables:
        discard(awaitable)


def _discard_unstarted(awaitables: Sequence[Awaitable[Any]]) -> None:
    for awaitable in awaitables:
        if (
            inspect.iscoroutine(awaitable)
            and inspect.getcoroutinestate(awaitable) == inspect.CORO_CREATED
        ):
            awaitable.close()


async def _wait(awaitable: Awaitable[T]) -> T:
    return await awaitable


async def _gather(awaitables: Sequence[Awaitable[Any]]) -> list[Any]:
    """Run the awaitables together and return their results in the order
    given. The first one to fail raises its error, and the rest are
    cancelled and awaited, so nothing is left running."""
    tasks = [asyncio.ensure_future(awaitable) for awaitable in awaitables]
    try:
        if tasks:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in tasks:
            if task.done() and not task.cancelled():
                error = task.exception()
                if error is not None:
                    raise error
        return [task.result() for task in tasks]
    finally:
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


def _serve(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    try:
        loop.run_forever()
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def start_loop(
    name: str = LOOP_THREAD,
) -> tuple[asyncio.AbstractEventLoop, threading.Thread]:
    """A new event loop that runs in a daemon thread of its own."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=_serve, args=(loop,), name=name, daemon=True
    )
    thread.start()
    return loop, thread


def stop_loop(
    loop: asyncio.AbstractEventLoop, thread: threading.Thread
) -> None:
    """Cancel what still runs on the loop (a thread that waits for it gets
    an answer), stop the loop, wait for the thread."""

    async def cancel_all() -> None:
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    if loop.is_running():
        try:
            asyncio.run_coroutine_threadsafe(cancel_all(), loop).result(5)
        except (concurrent.futures.TimeoutError, RuntimeError):
            logger.warning(
                "beanie.sync: the calls on the bridge loop did not end "
                "within 5 seconds of stop()"
            )
    loop.call_soon_threadsafe(loop.stop)
    thread.join()


class Bridge:
    """A loop that starts at the first `run()`, and a way to stop it."""

    def __init__(self, name: str = LOOP_THREAD) -> None:
        self._name = name
        self._lock = threading.Lock()
        self._state: (
            tuple[asyncio.AbstractEventLoop, threading.Thread] | None
        ) = None

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        state = self._state
        return None if state is None else state[0]

    def _start(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._state is None:
                self._state = start_loop(self._name)
            return self._state[0]

    def run(self, awaitable: Awaitable[T], timeout: float | None = None) -> T:
        return self._send("run", [awaitable], _wait(awaitable), timeout)

    def run_all(
        self,
        awaitables: Sequence[Awaitable[Any]],
        timeout: float | None = None,
    ) -> list[Any]:
        return self._send("run_all", awaitables, _gather(awaitables), timeout)

    def _send(
        self,
        name: str,
        awaitables: Sequence[Awaitable[Any]],
        job: Coroutine[Any, Any, Any],
        timeout: float | None,
    ) -> Any:
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            _discard_all(job, awaitables)
            raise SyncBridgeError(
                f"{name}() timeout must be None or a non-negative finite "
                f"number, got {timeout!r}",
                hint="Pass timeout=None or a non-negative finite number of "
                "seconds (for example timeout=5.0).",
            )
        for position, awaitable in enumerate(awaitables, 1):
            if not inspect.isawaitable(awaitable):
                _discard_all(job, awaitables)
                where = "" if name == "run" else f"argument {position} of "
                raise SyncBridgeError(
                    f"{where}{name}() needs something to await, got "
                    f"{type(awaitable).__name__}",
                    hint="A query is not awaited itself: end it with "
                    ".to_list() or .first_or_none(), or call the async "
                    "method, for example run(User.get(id)).",
                )
        running = running_loop()
        if running is not None:
            _discard_all(job, awaitables)
            raise SyncBridgeError(
                ON_BRIDGE_LOOP.format(name=name)
                if running is self.loop
                else IN_ASYNC_CODE.format(name=name),
                hint="Call the sync form from ordinary code, not from inside a running event loop; inside async code use `await`.",
            )
        loop = self._start()
        future = asyncio.run_coroutine_threadsafe(job, loop)
        try:
            return future.result(timeout)
        except concurrent.futures.CancelledError:
            raise SyncBridgeError(
                f"the bridge was stopped while {name}() was running",
                hint="Call stop() only when no other thread uses beanie.sync.",
            ) from None
        except concurrent.futures.TimeoutError:
            if future.done() and not future.cancelled():
                # it ended between the timeout and this line: its result,
                # or its own error, never the wait timeout
                return future.result()
            future.cancel()
            loop.call_soon_threadsafe(_discard_unstarted, awaitables)
            raise SyncTimeoutError(
                f"The call took longer than {timeout} seconds",
                hint="Raise timeout= or check the connection to the database.",
            ) from None

    def stop(self) -> None:
        running = running_loop()
        if running is not None:
            if running is self.loop:
                raise SyncBridgeError(
                    ON_BRIDGE_LOOP.format(name="stop"),
                    hint="Stop the bridge from outside its own loop thread.",
                )
            raise SyncBridgeError(
                "stop() was called from async code, where it would block "
                "the event loop.",
                hint="Call stop() from synchronous code outside a running "
                "event loop.",
            )
        with self._lock:
            state, self._state = self._state, None
        if state is None:
            return
        loop, thread = state
        stop_loop(loop, thread)

    def forget(
        self,
    ) -> tuple[asyncio.AbstractEventLoop, threading.Thread] | None:
        """
        Drop the loop without stopping it, in a forked child: the thread of
        the parent does not exist there. Returns what was dropped.
        """
        self._lock = threading.Lock()
        state, self._state = self._state, None
        return state


default = Bridge()

_inherited: list[Any] = []  # kept so the parent's loop is never finalised


def _after_fork() -> None:
    state = default.forget()
    if state is not None:
        _inherited.append(state)


_register_at_fork = getattr(os, "register_at_fork", None)  # not on Windows
if _register_at_fork is not None:
    _register_at_fork(after_in_child=_after_fork)


@atexit.register
def _stop_at_exit() -> None:
    default.stop()

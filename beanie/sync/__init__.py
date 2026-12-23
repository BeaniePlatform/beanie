from beanie.sync._bridge import default as _default

__all__ = ["run", "run_all", "stop"]

from collections.abc import Awaitable
from typing import Any, TypeVar

T = TypeVar("T")


def run(awaitable: Awaitable[T], *, timeout: float | None = None) -> T:
    """
    Run a Beanie call from sync code and return its result.

        count = run(User.find().count())

    The first call starts one event loop in a background thread, and every
    later call uses it, so all of them share one client and one pool. It is
    an error to call `run` from async code (use `await`) and from the bridge
    loop itself. After a fork the child starts a loop of its own.

    With `timeout`, a call that takes longer is cancelled and `TimeoutError`
    is raised.
    """
    return _default.run(awaitable, timeout)


def run_all(
    *awaitables: Awaitable[Any], timeout: float | None = None
) -> list[Any]:
    """
    Run several independent Beanie calls together in one trip to the loop
    and return their results in the order given:

        user, orders = run_all(User.get(uid), Order.find(...).to_list())

    This is faster than one `run()` per call: 10 `find_one` calls take about
    2.8 ms instead of 6.5 ms. The rules are those of `run()`: not from async
    code, and `timeout` cancels the calls that are not done and raises
    `TimeoutError`. If a call fails, its error is raised and the other calls
    are cancelled.
    """
    return _default.run_all(awaitables, timeout)


def stop() -> None:
    """
    Stop the loop, finish its async generators and wait for its thread. The
    next `run()` starts a new loop. At exit this runs by itself, so a worker
    only needs it to close the client first:

        run(client.close())
        stop()
    """
    _default.stop()

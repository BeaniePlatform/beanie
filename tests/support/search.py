"""Waiting for Atlas Search. An index that is `queryable` (what
`wait_for_search_indexes=True` of `init` waits for) is usable, but it may not
have caught up with the documents written a moment ago: `eventually` runs a
read again, with a deadline and not a fixed sleep, until its answer is what the
test expects."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")

TIMEOUT = 30.0
INTERVAL = 0.25


async def eventually(
    read: Callable[[], Awaitable[T]],
    expected: Callable[[T], bool],
    message: str,
    *,
    timeout: float = TIMEOUT,
) -> T:
    """The answer of `read()` as soon as `expected(answer)` is true. After
    `timeout` seconds the test fails with `message` and the last answer."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        answer = await read()
        if expected(answer):
            return answer
        if loop.time() >= deadline:
            raise AssertionError(
                f"{message}: after {timeout} seconds the last answer was "
                f"{answer!r}"
            )
        await asyncio.sleep(INTERVAL)

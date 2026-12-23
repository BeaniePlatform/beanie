"""Run awaitables together and wait for all of them."""

import asyncio
from collections.abc import Awaitable


async def gather_all(awaitables: list[Awaitable[object]]) -> None:
    """
    Run the awaitables together and wait until every one has finished, also
    when one fails. `asyncio.gather` alone raises the first error at once and
    leaves the others running in the background with their errors lost.

    Raises the first failure in the order of the awaitables as the same
    object, with the others added to it as notes. A cancellation of the
    caller cancels them all (as `asyncio.gather` does); a child that was
    cancelled on its own is raised before ordinary errors.
    """
    results = await asyncio.gather(*awaitables, return_exceptions=True)
    failures = [item for item in results if isinstance(item, BaseException)]
    if not failures:
        return
    stoppers = [item for item in failures if not isinstance(item, Exception)]
    first = stoppers[0] if stoppers else failures[0]
    for other in failures:
        if other is not first:
            first.add_note(f"{type(other).__name__}: {other!r}")
    raise first

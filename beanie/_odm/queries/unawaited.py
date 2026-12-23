"""A write query that is built and never awaited does nothing, and the code
that built it most likely forgot an `await`. Such a query gives one
RuntimeWarning when it is freed, like a coroutine that was never awaited.

A query keeps its `awaited` mark in a small object of its own, so the
finalizer does not hold the query. A step of a chain (`_evolve`) marks the
query it was made from as used: only the query a chain ends with is watched.
A query that is kept and awaited later is not touched.
"""

import warnings
import weakref
from typing import Any, Self

from beanie._odm.queries.chain import Evolving


class Mark:
    """Whether a query was awaited or used as the base of the next step."""

    __slots__ = ("awaited",)

    def __init__(self) -> None:
        self.awaited = False


def report(name: str, mark: Mark) -> None:
    if not mark.awaited:
        warnings.warn(
            f"{name} was created and never awaited (use await)",
            RuntimeWarning,
            stacklevel=2,
        )


class WatchedQuery:
    """The watch of a write query that has no chain steps: call
    `_start_watch()` when it is made and `_mark_awaited()` when it runs."""

    _mark: Mark | None = None

    def _start_watch(self) -> None:
        mark = Mark()
        self._mark = mark
        finalizer = weakref.finalize(self, report, type(self).__name__, mark)
        # a query that is still alive when the program ends is not reported
        finalizer.atexit = False

    def _mark_awaited(self) -> None:
        if self._mark is not None:
            self._mark.awaited = True


class UnawaitedWatch(WatchedQuery, Evolving):
    """The watch of a write query with chain steps: a step marks the query it
    was made from as used and the new query is watched."""

    def _evolve(self, **changes: Any) -> Self:
        made = super()._evolve(**changes)
        self._mark_awaited()
        made._start_watch()
        return made

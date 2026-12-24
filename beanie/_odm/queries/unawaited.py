"""A write query that is built and never awaited does nothing, and the code
that built it most likely forgot an `await`. Such a query gives one
RuntimeWarning when it is freed, like a coroutine that was never awaited.

A query keeps its `awaited` mark in a small object of its own, so the
finalizer does not hold the query. A step of a chain (`_evolve`) marks the
query it was made from as used: only the query a chain ends with is watched.
A query that is kept and awaited later is not touched.

A query used as its result names the forgotten `await` at once: `NoTruthValue`,
and for a read query `UnawaitedRead`.
"""

import warnings
import weakref
from typing import TYPE_CHECKING, Any, NoReturn, Self

from beanie._odm.queries.chain import Evolving
from beanie._odm.utils.query_checks import refuse_unawaited_query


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


class NoTruthValue:
    """A query that was not awaited has no truth value: `bool()` raises
    `QueryError` with the `await` hint."""

    def __bool__(self) -> bool:
        raise refuse_unawaited_query(self, "has no truth value")


class UnawaitedRead(NoTruthValue):
    """A read query is not its result: iterating it, taking its length or one
    item raises `QueryError` with the `await` hint, as its truth value does."""

    # Hidden from type checkers, so they keep reporting a loop, `len()` or an
    # index on a query as an error before the program runs.
    if not TYPE_CHECKING:
        # No `__iter__`: Python iterates through `__getitem__`, and a query
        # does not count as an `Iterable`, so a list operator and the encoder
        # still refuse it as a value of a wrong type.
        def __getitem__(self, key: object) -> NoReturn:
            raise refuse_unawaited_query(self, "cannot be indexed or iterated")

        def __len__(self) -> NoReturn:
            raise refuse_unawaited_query(self, "has no length")

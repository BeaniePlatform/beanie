"""BEANI-2094 (row 782 A of Roman): a write query that is built and never
awaited gives a RuntimeWarning when it is freed, and the tests run with
warnings as errors. A test that only INSPECTS a built query (its type, its
filter, the error of a call) and never runs it says so with `discard(query)`.
A test with a database awaits the query instead."""

from typing import TypeVar

from beanie._odm.queries.unawaited import WatchedQuery

Q = TypeVar("Q")


def discard(query: Q) -> Q:
    """Declare that this query is not meant to run. Returns the query, so the
    call can wrap an expression. A query that is not watched (a read query)
    has nothing to discard: that is a mistake of the test and fails loudly."""
    if not isinstance(query, WatchedQuery):
        raise TypeError(f"{type(query).__name__} is not a watched write query")
    query._mark_awaited()
    return query

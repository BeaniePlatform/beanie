"""
The shape of a query: a collection and an aggregation pipeline.

A query is plain MongoDB, `{"collection": "orders", "pipeline": [...]}`, with
an optional `limit` for the rows returned. This module checks only the shape
and finds which collections the pipeline reads. What a pipeline may do is
decided by the gate in `DataService.aggregate`, not here.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from dataclasses import KW_ONLY, dataclass
from typing import Any

from beanie._codec.ejson import (
    MAX_DEPTH,  # the BSON nesting limit, 100
    from_ejson,
)
from beanie._pipeline import reads_of
from beanie.exceptions import AccessError, MalformedQueryError, QueryError
from beanie.platform.explore._errors import suggestion

# The range of a whole number in BSON. A bigger one cannot be sent to the
# server: the driver raises OverflowError.
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1


def beyond_int64(value: Any) -> bool:
    """Whether `value` is a whole number that BSON cannot hold."""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and not INT64_MIN <= value <= INT64_MAX
    )


QUERY_KEYS = ("collection", "pipeline", "limit", "show")
SHOWS = ("table", "documents", "bars", "line")
SHOW_KEYS = ("as", "x", "y")
SHAPE = '{"collection": "orders", "pipeline": [{"$match": {...}}, ...]}'


@dataclass(frozen=True, slots=True)
class Query:
    collection: str
    pipeline: list[dict[str, Any]]
    limit: int | None = None
    reads: tuple[str, ...] = ()
    _: KW_ONLY
    sampled: bool = False
    show: Mapping[str, str] | None = None
    # the collections a `$out` or `$merge` stage writes (never part of `reads`)
    writes: tuple[str, ...] = ()

    def require_read_only(self) -> None:
        """
        :raises MalformedQueryError: the pipeline has a write stage (`$out`,
            `$merge`), which is neither run nor kept
        """
        if self.writes:
            raise MalformedQueryError(
                "queries only read; a query that writes ($out, $merge) is neither run nor saved",
                hint="Use the reading part; change documents with the change tool or on their own page.",
            )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "collection": self.collection,
            "pipeline": self.pipeline,
            "reads": list(self.reads),
        }
        if self.limit is not None:
            data["limit"] = self.limit
        if self.show:
            data["show"] = dict(self.show)
        return data

    def stored(self) -> dict[str, Any]:
        """The query as it is kept: without what is derived from it."""
        data: dict[str, Any] = {
            "collection": self.collection,
            "pipeline": copy.deepcopy(self.pipeline),
        }
        if self.limit is not None:
            data["limit"] = self.limit
        if self.show:
            data["show"] = dict(self.show)
        return data


# The longest query, as text: the one limit for a query typed in the panel,
# one given to a tool and one that is saved.
MAX_QUERY_CHARS = 20_000


def require_query_size(query: Mapping[str, Any] | str) -> None:
    """Refuse a query longer than `MAX_QUERY_CHARS` (a query given as an
    object is measured as the JSON text it is written as)."""
    if isinstance(query, str):
        text = query
    else:
        try:
            text = json.dumps(query, default=str)
        except (TypeError, ValueError) as error:
            raise MalformedQueryError(
                "the query cannot be written as JSON",
                hint="Use text for every key and JSON values only.",
            ) from error
    size = len(text)
    if size > MAX_QUERY_CHARS:
        raise MalformedQueryError(
            "the query is too long",
            hint=f"A query may have at most {MAX_QUERY_CHARS} characters; "
            "shorten it.",
        )


def parse_query(data: Any) -> Query:
    if not isinstance(data, Mapping):
        raise MalformedQueryError(
            "a query is an object like " + SHAPE,
            hint="Give the collection and the aggregation pipeline.",
        )
    for key in data:
        if key not in QUERY_KEYS:
            raise MalformedQueryError(
                f"unknown key '{key}' in the query"
                + suggestion(key, QUERY_KEYS)
                + ". A query is "
                + SHAPE,
                hint="A query has: " + ", ".join(QUERY_KEYS) + ".",
            )
    collection = data.get("collection")
    if not isinstance(collection, str) or not collection:
        raise MalformedQueryError(
            "the query needs 'collection', the name of the collection to read",
            hint="Write the query like this: " + SHAPE + ".",
        )
    pipeline = data.get("pipeline", [])
    if not isinstance(pipeline, list):
        raise MalformedQueryError(
            "the pipeline is a list of stages",
            hint='For example [{"$match": {"plan": "pro"}}, {"$count": "n"}].',
            path="pipeline",
        )
    for number, stage in enumerate(pipeline):
        where = f"pipeline[{number}]"
        if not isinstance(stage, Mapping):
            raise MalformedQueryError(
                'a stage is an object like {"$match": {...}}',
                path=where,
                hint='Write every stage as an object with one operator, for example {"$match": {"plan": "pro"}}.',
            )
        if len(stage) != 1:
            raise MalformedQueryError(
                "a stage has exactly one key, the stage name",
                hint='For example {"$match": {...}}; put each stage in its '
                "own object.",
                path=where,
            )
    limit = data.get("limit")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
    ):
        raise MalformedQueryError(
            f"limit must be a positive integer, got {limit!r}",
            hint='Give a whole number from 1 up, for example "limit": 100, or leave limit out.',
        )
    if beyond_int64(limit):
        raise MalformedQueryError(
            f"limit {limit} is outside the range of a whole number (int64)",
            hint=f"Use a limit up to {INT64_MAX}.",
            path="limit",
        )
    show = _show(data["show"]) if "show" in data else None
    reads = [collection]
    sampled = _scan(pipeline)
    try:
        decoded = [from_ejson(dict(stage)) for stage in pipeline]
    except AccessError as error:
        raise MalformedQueryError(
            str(error), hint=error.beanie_hint, path="pipeline"
        ) from error
    try:
        touched = reads_of(decoded)
    except QueryError as error:
        raise MalformedQueryError(
            str(error), hint=error.beanie_hint, path="pipeline"
        ) from error
    reads.extend(name for name in touched.reads if name not in reads)
    stages = copy.deepcopy([dict(stage) for stage in pipeline])
    return Query(
        collection=collection,
        pipeline=stages,
        limit=limit,
        reads=tuple(reads),
        writes=touched.writes,
        sampled=sampled,
        show=show,
    )


def _show(value: Any) -> dict[str, str]:
    """How the client should draw the answer: a hint, never part of the data."""
    if not isinstance(value, Mapping):
        raise MalformedQueryError(
            'show is an object like {"as": "bars", "x": ..., "y": ...}',
            path="show",
            hint='Write show as an object, for example {"as": "bars", "x": "country", "y": "total"}.',
        )
    for key in value:
        if key not in SHOW_KEYS:
            raise MalformedQueryError(
                f"unknown key '{key}' in show" + suggestion(key, SHOW_KEYS),
                hint="These show keys exist: " + ", ".join(SHOW_KEYS) + ".",
                path="show",
            )
    kind = value.get("as")
    if kind not in SHOWS:
        raise MalformedQueryError(
            "show needs 'as' with one of: " + ", ".join(SHOWS),
            hint='For example {"as": "bars", "x": "country", "y": "total"}.',
            path="show",
        )
    axes = {key: value[key] for key in ("x", "y") if key in value}
    for key, name in axes.items():
        if not isinstance(name, str) or not name:
            raise MalformedQueryError(
                f"show {key} is the name of a field",
                path="show",
                hint='Give the field name as text, for example "x": "country".',
            )
    if kind in ("table", "documents") and axes:
        raise MalformedQueryError(
            f"{kind} has no x or y, they are for bars and line",
            path="show",
            hint="Remove x and y, or use as bars or line when the answer has two axes.",
        )
    if kind in ("bars", "line"):
        for key in ("x", "y"):
            if key not in axes:
                raise MalformedQueryError(
                    f"show as {kind} needs {key}, a field name",
                    path="show",
                    hint='Add the missing axis as a field name, for example {"as": "bars", "x": "country", "y": "total"}.',
                )
    return {"as": kind, **axes}


def _scan(pipeline: list[Any]) -> bool:
    """
    One walk over the whole pipeline, without recursion: it says whether a
    `$sample` is in it and refuses a nesting deeper than `MAX_DEPTH` (the
    stage is 1, each object or list inside it adds 1; a deeper text is
    refused before any walk of the tree can run out of stack). The collections
    that stages join to (at any depth) are added to `reads` by the one rule of
    `pipeline_sources`.
    """
    sampled = False
    stack: list[tuple[Any, int, int]] = [
        (stage, 1, number)
        for number, stage in reversed(list(enumerate(pipeline)))
    ]
    while stack:
        node, depth, number = stack.pop()
        if beyond_int64(node):
            raise MalformedQueryError(
                f"the number {node} is outside the range of a whole number "
                "(int64)",
                hint=f"Use a whole number from {INT64_MIN} to {INT64_MAX}, "
                "or a decimal number (for example 1e30).",
                path=f"pipeline[{number}]",
            )
        if depth > MAX_DEPTH and isinstance(node, Mapping | list | tuple):
            raise MalformedQueryError(
                f"the pipeline is nested more than {MAX_DEPTH} levels deep",
                hint="Flatten the stages and the conditions; a real "
                f"pipeline does not need more than {MAX_DEPTH} levels.",
                path="pipeline",
            )
        if isinstance(node, Mapping):
            if "$sample" in node:
                sampled = True
            stack.extend(
                (value, depth + 1, number)
                for value in reversed(list(node.values()))
            )
        elif isinstance(node, list | tuple):
            stack.extend((item, depth + 1, number) for item in reversed(node))
    return sampled

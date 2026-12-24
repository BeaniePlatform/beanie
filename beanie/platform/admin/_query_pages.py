"""
The query page: write a MongoDB aggregation pipeline, read the answer, see
what it costs, and a profile of the fields the query uses. Queries can be
saved by name and used again.

The query goes through `QueryRunner`, so it is costed with the server's own
plan and run by the data service: the policy and the
limits apply as everywhere else. Saved queries are kept in the store of the
panel; with a backing (the server mode) each save is also written to the
service collection of the database, so every instance shares them.

The page stands on its own (`/query`, the query says which collection it
reads) and is also the Query tab of a collection (`/c/orders/query`), which
opens with a query on that collection.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import quote

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from markupsafe import Markup
from pymongo.errors import PyMongoError

from beanie import charts
from beanie._cells import describe
from beanie._codec.ejson import to_ejson
from beanie._json import loads_bounded
from beanie._numbers import number_of
from beanie._rights import Right
from beanie.exceptions import (
    AccessError,
    ChartError,
    CollectionNotFoundError,
    JournalError,
    MalformedQueryError,
    StateError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._query_run import QueryResult, QueryRunner
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import (
    field_completion_items,
    field_paths,
    highlight_json,
    outline,
    summary_of,
    type_name,
)
from beanie.platform.admin._common import (
    Render,
    link,
    open_names,
    opener,
    tab_links,
)
from beanie.platform.admin._field_stats import compute_stats
from beanie.platform.admin._notebooks import cannot_draw
from beanie.platform.admin._shell import (
    keeper_of,
    reader_of,
    saved_address,
)
from beanie.platform.explore._spec import (
    QUERY_KEYS,
    parse_query,
    require_query_size,
)

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

MAX_COLUMNS = 12
BAR_COLUMN_TYPES = frozenset({"Decimal128", "double"})
SAFE_FIELD = re.compile(r"[A-Za-z0-9_.\-]+")
VALUE_ROWS = 3
CHART_ID = "query-chart"
RESULT_VIEWS: tuple[str, ...] = ("list", "json", "table")
QUERY_MODES: tuple[str, ...] = ("find", "aggregate", "update")
DEFAULT_FIND_LIMIT = 20
DEFAULT_FIND_TEXT = "{}"
DEFAULT_UPDATE_FILTER = "{}"
DEFAULT_UPDATE_TEXT = '{\n  "$set": {}\n}'
_ENVELOPE_KEYS = frozenset(QUERY_KEYS)
FIND_OPERATORS: tuple[dict[str, str], ...] = (
    {"label": "$eq", "kind": "op", "detail": "equals value"},
    {"label": "$ne", "kind": "op", "detail": "not equal to value"},
    {"label": "$gt", "kind": "op", "detail": "greater than"},
    {"label": "$gte", "kind": "op", "detail": "greater than or equal"},
    {"label": "$lt", "kind": "op", "detail": "less than"},
    {"label": "$lte", "kind": "op", "detail": "less than or equal"},
    {"label": "$in", "kind": "op", "detail": "match any value in array"},
    {"label": "$nin", "kind": "op", "detail": "match none of values in array"},
    {"label": "$exists", "kind": "op", "detail": "match documents with field"},
    {"label": "$regex", "kind": "op", "detail": "regular expression match"},
    {"label": "$and", "kind": "op", "detail": "logical AND of clauses"},
    {"label": "$or", "kind": "op", "detail": "logical OR of clauses"},
    {"label": "$nor", "kind": "op", "detail": "logical NOR of clauses"},
    {"label": "$not", "kind": "op", "detail": "invert query expression"},
    {"label": "$elemMatch", "kind": "op", "detail": "match array element"},
    {"label": "$size", "kind": "op", "detail": "match array length"},
    {"label": "$type", "kind": "op", "detail": "match BSON type"},
)
UPDATE_OPERATOR_ITEMS: tuple[dict[str, str], ...] = (
    {"label": "$set", "kind": "update", "detail": "set field values"},
    {"label": "$unset", "kind": "update", "detail": "remove fields"},
    {"label": "$inc", "kind": "update", "detail": "increment numeric field"},
    {"label": "$mul", "kind": "update", "detail": "multiply numeric field"},
    {"label": "$min", "kind": "update", "detail": "update if less than current"},
    {
        "label": "$max",
        "kind": "update",
        "detail": "update if greater than current",
    },
    {"label": "$rename", "kind": "update", "detail": "rename a field"},
    {"label": "$push", "kind": "update", "detail": "append value to array"},
    {"label": "$pull", "kind": "update", "detail": "remove matching items"},
    {"label": "$addToSet", "kind": "update", "detail": "add unique array item"},
    {"label": "$pop", "kind": "update", "detail": "remove first or last item"},
    {
        "label": "$currentDate",
        "kind": "update",
        "detail": "set field to current date",
    },
)
AGGREGATE_STAGES: tuple[dict[str, str], ...] = (
    {"label": "$match", "kind": "stage", "detail": "filter documents"},
    {"label": "$group", "kind": "stage", "detail": "group documents by _id"},
    {"label": "$sort", "kind": "stage", "detail": "order documents"},
    {"label": "$limit", "kind": "stage", "detail": "cap document count"},
    {"label": "$skip", "kind": "stage", "detail": "skip leading documents"},
    {"label": "$project", "kind": "stage", "detail": "reshape document fields"},
    {"label": "$addFields", "kind": "stage", "detail": "add computed fields"},
    {"label": "$set", "kind": "stage", "detail": "add or overwrite fields"},
    {"label": "$unset", "kind": "stage", "detail": "remove fields"},
    {"label": "$unwind", "kind": "stage", "detail": "deconstruct array field"},
    {
        "label": "$lookup",
        "kind": "stage",
        "detail": "left outer join collection",
    },
    {"label": "$count", "kind": "stage", "detail": "count pipeline documents"},
    {"label": "$facet", "kind": "stage", "detail": "parallel sub-pipelines"},
    {
        "label": "$bucket",
        "kind": "stage",
        "detail": "categorize into boundaries",
    },
    {
        "label": "$sortByCount",
        "kind": "stage",
        "detail": "group and sort by count",
    },
    {
        "label": "$replaceRoot",
        "kind": "stage",
        "detail": "promote embedded document",
    },
)
AGGREGATE_ACCUMULATORS: tuple[dict[str, str], ...] = (
    {"label": "$sum", "kind": "acc", "detail": "sum of numeric values"},
    {"label": "$avg", "kind": "acc", "detail": "average of numeric values"},
    {"label": "$min", "kind": "acc", "detail": "minimum value"},
    {"label": "$max", "kind": "acc", "detail": "maximum value"},
    {"label": "$first", "kind": "acc", "detail": "first value in group"},
    {"label": "$last", "kind": "acc", "detail": "last value in group"},
    {"label": "$push", "kind": "acc", "detail": "collect values into array"},
    {"label": "$addToSet", "kind": "acc", "detail": "collect unique values"},
)
AGGREGATE_EXPRESSIONS: tuple[dict[str, str], ...] = (
    {"label": "$cond", "kind": "expr", "detail": "conditional if/then/else"},
    {"label": "$ifNull", "kind": "expr", "detail": "fallback when null"},
    {"label": "$concat", "kind": "expr", "detail": "concatenate strings"},
    {
        "label": "$dateToString",
        "kind": "expr",
        "detail": "format date as string",
    },
    {"label": "$filter", "kind": "expr", "detail": "filter array elements"},
    {"label": "$map", "kind": "expr", "detail": "transform array elements"},
    {"label": "$size", "kind": "expr", "detail": "length of array"},
)
MQL_OPERATORS: tuple[str, ...] = tuple(
    item["label"]
    for item in (*AGGREGATE_STAGES, *AGGREGATE_ACCUMULATORS, *FIND_OPERATORS)
)
UPDATE_OPERATORS: tuple[str, ...] = tuple(
    item["label"] for item in UPDATE_OPERATOR_ITEMS
)


def _loads_json(text: str) -> Any:
    """Parse JSON text with bounded nesting, converting deep nesting to JSONDecodeError."""
    try:
        return loads_bounded(text)
    except RecursionError as error:
        raise json.JSONDecodeError(
            "JSON is nested too deeply", text, 0
        ) from error


def describe_query_error(error: Exception) -> str:
    text = describe_error(error)
    path = getattr(error, "path", None)
    return f"{text} (at {path})" if path else text


def detect_query_mode(
    qmode: str | None, q: str | None, use: str | None
) -> str:
    """Choose `find`, `aggregate`, or `update` from explicit `qmode` or the
    shape of `q` (filter `{...}` -> `find`, pipeline `[...]` or envelope -> `aggregate`)."""
    if qmode in QUERY_MODES:
        return qmode
    if use:
        return "aggregate"
    if q is not None:
        try:
            raw = _loads_json(q)
        except json.JSONDecodeError:
            return "aggregate" if q.lstrip().startswith("[") else "find"
        if isinstance(raw, list):
            return "aggregate"
        if (
            isinstance(raw, dict)
            and raw
            and set(raw) <= _ENVELOPE_KEYS
            and ("collection" in raw or "pipeline" in raw)
        ):
            return "aggregate"
        return "find"
    return "find"


def _parse_sort_json(sort_text: str) -> dict[str, Any] | None:
    """Parse an optional Sort JSON string into a non-empty dict, or None."""
    stripped = sort_text.strip()
    if not stripped:
        return None
    try:
        sort_obj = _loads_json(stripped)
    except json.JSONDecodeError as error:
        raise MalformedQueryError(
            f"Sort is not valid JSON: {error.msg}",
            hint='Use a JSON object like {"created_at": -1}.',
        ) from error
    if not isinstance(sort_obj, dict) or not sort_obj:
        raise MalformedQueryError(
            "Sort must be a non-empty JSON object",
            hint='Use a JSON object like {"created_at": -1}.',
        )
    return sort_obj


def _parse_skip_int(skip_text: str) -> int:
    """Parse an optional Skip string into a non-negative integer (default 0)."""
    stripped = skip_text.strip()
    if not stripped:
        return 0
    try:
        value = int(stripped)
    except ValueError as error:
        raise MalformedQueryError(
            "Skip must be a non-negative whole number",
            hint="Use 0 or a positive integer such as 20.",
        ) from error
    if value < 0:
        raise MalformedQueryError(
            "Skip must be at least 0",
            hint="Use 0 or a positive integer such as 20.",
        )
    return value


def _parse_limit_int(
    limit_text: str, *, default: int | None
) -> int | None:
    """Parse an optional Limit string into a positive integer or `default`."""
    stripped = limit_text.strip()
    if not stripped:
        return default
    try:
        value = int(stripped)
    except ValueError as error:
        raise MalformedQueryError(
            "Limit must be a positive whole number",
            hint="Use a positive integer such as 20.",
        ) from error
    if value < 1:
        raise MalformedQueryError(
            "Limit must be at least 1",
            hint="Use a positive integer such as 20.",
        )
    return value


def build_find_query(
    filter_text: str,
    sort_text: str,
    limit_text: str,
    default_collection: str | None,
    *,
    skip_text: str = "",
) -> dict[str, Any]:
    """Turn Find-mode inputs (filter JSON, optional sort JSON, skip int, limit int)
    into the query dict `parse_query` expects."""
    stripped = filter_text.strip()
    raw = _loads_json(stripped) if stripped else {}
    if not isinstance(raw, dict):
        raise MalformedQueryError(
            "a query is a JSON array (pipeline) or object (filter)",
            hint='Write a MongoDB filter like {"status": "paid"} or switch to Aggregate for a pipeline.',
        )
    if (
        raw
        and set(raw) <= _ENVELOPE_KEYS
        and ("collection" in raw or "pipeline" in raw)
    ):
        return raw
    stages: list[dict[str, Any]] = []
    if raw:
        stages.append({"$match": raw})
    sort_obj = _parse_sort_json(sort_text)
    if sort_obj is not None:
        stages.append({"$sort": sort_obj})
    skip_val = _parse_skip_int(skip_text)
    if skip_val > 0:
        stages.append({"$skip": skip_val})
    limit_val = _parse_limit_int(limit_text, default=DEFAULT_FIND_LIMIT)
    if limit_val is not None:
        stages.append({"$limit": limit_val})
    return {
        "collection": default_collection or "",
        "pipeline": stages,
    }


def normalize_query(
    raw: Any, default_collection: str | None
) -> dict[str, Any]:
    """Turn pure MQL (pipeline array or find filter object) or a legacy
    `{collection, pipeline}` envelope into the query dict `parse_query` expects."""
    if isinstance(raw, list):
        return {
            "collection": default_collection or "",
            "pipeline": raw,
        }
    if isinstance(raw, dict):
        if (
            raw
            and set(raw) <= _ENVELOPE_KEYS
            and ("collection" in raw or "pipeline" in raw)
        ):
            return raw
        pipeline = [{"$match": raw}] if raw else []
        return {
            "collection": default_collection or "",
            "pipeline": pipeline,
        }
    raise MalformedQueryError(
        "a query is a JSON array (pipeline) or object (filter)",
        hint='Write a MongoDB pipeline like [{"$limit": 20}] or a filter like {"status": "paid"}.',
    )


def table_of(result: QueryResult) -> tuple[list[str], list[list[Any]]]:
    """Columns (keys in the order they first appear) and the cells."""
    columns: list[str] = []
    for document in result.page.documents:
        if isinstance(document, dict):
            for key in document:
                if key not in columns and len(columns) < MAX_COLUMNS:
                    columns.append(key)
    rows = [
        [describe(document.get(column), table=True) for column in columns]
        for document in result.page.documents
        if isinstance(document, dict)
    ]
    return columns, rows


LINE = 72


def compact_pipeline(pipeline: list[Any]) -> str:
    """A pipeline with one stage to a line, a long stage by its keys."""
    lines = []
    for stage in pipeline:
        text = json.dumps(stage, ensure_ascii=False)
        if len(text) > LINE and isinstance(stage, dict) and len(stage) == 1:
            ((op, body),) = stage.items()
            if isinstance(body, dict) and body:
                items = [
                    f"{json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}"
                    for key, value in body.items()
                ]
                text = (
                    "{"
                    + json.dumps(op)
                    + ": {"
                    + ",\n     ".join(items)
                    + "}}"
                )
        lines.append("  " + text)
    return "[\n" + ",\n".join(lines) + "\n]"


def compact_query(query: dict[str, Any]) -> str:
    """A query as text, a stage to a line, the way a person writes it."""
    lines = []
    for key, value in query.items():
        if key == "pipeline" and isinstance(value, list) and value:
            stages = ",\n".join(
                "    " + json.dumps(stage, ensure_ascii=False)
                for stage in value
            )
            lines.append(f'  "pipeline": [\n{stages}\n  ]')
        else:
            lines.append(
                f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}"
            )
    return "{\n" + ",\n".join(lines) + "\n}"


def bars_for(
    result: QueryResult, columns: list[str]
) -> tuple[int | None, list[int | None]]:
    """The column that gets a bar (money like: decimals and doubles) and the
    width of each bar in percent of the largest value."""
    documents = [d for d in result.page.documents if isinstance(d, dict)]
    for index, column in enumerate(columns):
        values = [number_of(d.get(column)) for d in documents]
        kinds = {describe(d.get(column)).type for d in documents}
        if (
            documents
            and kinds <= BAR_COLUMN_TYPES
            and all(v is not None for v in values)
        ):
            largest = max(abs(v) for v in values if v is not None) or 1.0
            return index, [
                round(abs(v) / largest * 100) if v is not None else None
                for v in values
            ]
    return None, []


def chart_of(
    result: QueryResult, shown: Any
) -> tuple[Markup | None, str | None]:
    """The chart a query asked for with `show` (bars or line), drawn by the
    chart engine, and the reason when it cannot be drawn. `show` is only a
    hint: the table stays."""
    if not shown or shown.get("as") not in ("bars", "line"):
        return None, None
    draw = charts.bar if shown["as"] == "bars" else charts.line
    x, y = shown["x"], shown["y"]
    documents = [d for d in result.page.documents if isinstance(d, dict)]
    try:
        chart = draw(documents, x, y, title=f"{y} by {x}")
    except ChartError as error:
        return None, cannot_draw(shown["as"], error)
    return Markup(chart.html(id=CHART_ID)), None


def first_filter_field(pipeline: Any) -> str | None:
    for stage in pipeline if isinstance(pipeline, list) else []:
        flt = stage.get("$match") if isinstance(stage, dict) else None
        if isinstance(flt, dict):
            for key in flt:
                if isinstance(key, str) and not key.startswith("$"):
                    return key
    return None


def first_summed_field(pipeline: Any) -> str | None:
    for stage in pipeline if isinstance(pipeline, list) else []:
        group = stage.get("$group") if isinstance(stage, dict) else None
        for key, spec in group.items() if isinstance(group, dict) else []:
            if key == "_id" or not isinstance(spec, dict):
                continue
            for op, source in spec.items():
                if (
                    op in ("$sum", "$avg", "$min", "$max")
                    and isinstance(source, str)
                    and source.startswith("$")
                ):
                    return source[1:]
    return None


def values_card(stats: dict[str, Any]) -> dict[str, Any]:
    """The most common values of a field, the rest gathered as `other`."""
    common = stats["common"]
    shown = list(common)
    if len(common) > VALUE_ROWS + 1:
        shown = common[:VALUE_ROWS]
        rest = common[VALUE_ROWS:]
        shown.append(
            {
                "cell": None,
                "name": f"other ({len(rest)} values)",
                "share": sum(v["share"] for v in rest),
            }
        )
    rows = [
        {
            "name": v["cell"].text if v["cell"] is not None else v["name"],
            "share": f"{v['share']:.1f}%",
            "width": max(1, round(v["share"])) if v["share"] > 0 else 0,
        }
        for v in shown
    ]
    kinds = [type_name(k["type"]) for k in stats["mix"] if k["type"] != "null"]
    whole = (
        "all have the field"
        if stats["present_share"] >= 99.95
        else f"{stats['present_share']:.1f}% have the field"
    )
    return {
        "field": stats["field"],
        "rows": rows,
        "note": f"{stats['total']} documents · {whole}"
        + (f" · type {' or '.join(kinds[:2])}" if kinds else ""),
    }


def spread_card(field: str, stats: dict[str, Any]) -> dict[str, Any] | None:
    spread = stats.get("spread")
    if not spread:
        return None
    figures = [("min", spread["min"])]
    names = {
        "median": "median",
        "90th percentile": "p90",
        "99th percentile": "p99",
    }
    figures += [(names.get(n, n), v) for n, v in spread["percentiles"]]
    if len(figures) == 1:
        figures.append(("average", spread["avg"]))
    figures.append(("max", spread["max"]))
    note = (
        f"from a sample of {stats['sample_size']} documents"
        if stats["sampled"]
        else f"over all {stats['total']} documents"
    )
    if spread["percentiles_missing"]:
        note += " · the median and percentiles need MongoDB 7.0"
    return {
        "field": field,
        "figures": figures,
        "bars": [min(100, round(b["share"])) for b in spread["histogram"]],
        "note": note,
    }


@dataclass
class Ran:
    """What one visit to the query page worked out from the text."""

    result: QueryResult | None = None
    pipeline: Any = None
    parsed: Any = None
    checked: Any = None
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    seconds: float = 0.0


class QueryPages:
    """The handlers of these pages, one method each."""

    def __init__(self, state: AdminState, render: Render) -> None:
        self.state = state
        self.render = render
        self.open_collection = opener(state, render)

    def default_query(
        self, collection: str = "", *, qmode: str = "find"
    ) -> str:
        del collection
        if qmode == "aggregate":
            return compact_pipeline([{"$limit": 20}])
        return DEFAULT_FIND_TEXT

    async def profile_of(
        self,
        service: DataService,
        parsed: Any,
        wanted: str | None,
    ) -> dict[str, Any]:
        """The values of one field and the spread of another, for the side."""
        nothing: dict[str, Any] = {
            "common": None,
            "spread": None,
            "pick": True,
        }
        source = parsed.get("collection") if isinstance(parsed, dict) else None
        if not isinstance(source, str):
            return nothing
        if source not in await service.collection_names():
            return nothing
        try:
            schema = service.declared(source)
        except (AccessError, PyMongoError):
            return nothing
        choices = set(field_paths(schema.root))
        stages = parsed.get("pipeline")

        def usable(name: str | None) -> str | None:
            if name and name in choices and SAFE_FIELD.fullmatch(name):
                return name
            return None

        look = usable(wanted) or usable(first_filter_field(stages))
        total = usable(first_summed_field(stages))
        values = spread = None
        try:
            if look:
                values = values_card(
                    await compute_stats(service, source, look)
                )
            if total:
                spread = spread_card(
                    total, await compute_stats(service, source, total)
                )
        except (AccessError, PyMongoError):
            pass
        return {
            "common": values,
            "spread": spread,
            "pick": values is None and spread is None,
        }

    async def reach(
        self, request: Request, collection: str | None
    ) -> tuple[DataService | None, Any]:
        """The data service for the page, or the page that says why not."""
        if collection is not None:
            return await self.open_collection(request, collection)
        service = await self.state.ensure(request)
        if service is not None:
            return service, None
        return None, await self.render(
            request,
            "error.html",
            status=503,
            heading="The database cannot be reached",
            message=self.state.error,
        )

    async def validate(
        self,
        service: DataService,
        text: str,
        ran: Ran,
        *,
        default_collection: str | None = None,
        qmode: str = "aggregate",
        sort_text: str = "",
        skip_text: str = "",
        limit_text: str = "",
    ) -> None:
        """Read the text as a query and check it. Raises what is wrong."""
        require_query_size(text)
        if qmode == "find":
            ran.parsed = build_find_query(
                text,
                sort_text,
                limit_text,
                default_collection,
                skip_text=skip_text,
            )
        else:
            raw = _loads_json(text)
            ran.parsed = normalize_query(raw, default_collection)
        ran.checked = parse_query(ran.parsed)
        ran.pipeline = ran.checked.pipeline
        known = sorted(await service.collection_names())
        for source in ran.checked.reads:
            if source not in known:
                raise CollectionNotFoundError(
                    f"there is no collection '{source}'",
                    hint="Collections: " + (", ".join(known) or "none") + ".",
                )
            service.require_read(source)
        ran.checked.require_read_only()

    async def perform(self, service: DataService, ran: Ran, mode: str) -> None:
        """Run the query, or only plan it (with real executionStats), and time it."""
        runner = QueryRunner(service)
        started = time.perf_counter()
        ran.result = (
            await runner.plan(ran.parsed, execution_stats=True)
            if mode == "plan"
            else await runner.run(ran.parsed)
        )
        ran.seconds = time.perf_counter() - started
        ran.columns, ran.rows = table_of(ran.result)

    async def execute(
        self,
        service: DataService,
        text: str,
        mode: str,
        run: bool,
        problems: list[str],
        *,
        default_collection: str | None = None,
        qmode: str = "aggregate",
        sort_text: str = "",
        skip_text: str = "",
        limit_text: str = "",
    ) -> Ran:
        """Check the text and, when asked, run it. Problems go to the list."""
        ran = Ran()
        try:
            await self.validate(
                service,
                text,
                ran,
                default_collection=default_collection,
                qmode=qmode,
                sort_text=sort_text,
                skip_text=skip_text,
                limit_text=limit_text,
            )
            if run:
                await self.perform(service, ran, mode)
        except json.JSONDecodeError as error:
            if run:
                problems.append(f"The query is not valid JSON: {error.msg}")
        except (MalformedQueryError, CollectionNotFoundError) as error:
            if run:
                problems.append(describe_query_error(error))
        except (AccessError, PyMongoError) as error:
            if run:
                problems.append(describe_query_error(error))
        return ran

    def look(self, ran: Ran, mode: str, problems: list[str]) -> dict[str, Any]:
        """How the answer is drawn: warnings, bars, a chart, the rows."""
        result = ran.result
        warnings = []
        if result is not None:
            warnings = [
                *(result.cost.warnings if result.cost else ()),
                *result.page.warnings,
            ]
        bar_column: int | None = None
        widths: list[int | None] = []
        chart: Markup | None = None
        if result is not None and mode != "plan":
            bar_column, widths = bars_for(result, ran.columns)
            chart, why = chart_of(result, ran.checked.show)
            if why:
                problems.append(why)
        answer = [
            {
                "cells": row,
                "bar": widths[index] if bar_column is not None else None,
            }
            for index, row in enumerate(ran.rows)
        ]
        return {
            "warnings": warnings,
            "bar_column": bar_column,
            "chart": chart,
            "rows": answer,
        }

    async def saved_list(
        self, request: Request, base: str, service: DataService
    ) -> list[dict[str, Any]]:
        viewer = reader_of(request, await open_names(service))
        return [
            {
                "name": row["name"],
                "address": row["address"],
                "use": link(request, base, [("use", row["address"])]),
                "description": row["description"],
                # only an administrator sees whose a query is
                "owner": row["owner_label"] if viewer["admin"] else None,
            }
            for row in self.state.saved_store(request).entries(**viewer)
        ]

    async def show(
        self,
        request: Request,
        collection: str | None,
        *,
        text: str,
        mode: str,
        problems: list[str],
        run: bool,
        status: int = 200,
        profile: str | None = None,
        selected_collection: str | None = None,
        view: str | None = None,
        qmode: str = "find",
        sort_text: str = "",
        skip_text: str = "0",
        limit_text: str = str(DEFAULT_FIND_LIMIT),
        update_filter: str = DEFAULT_UPDATE_FILTER,
        update_text: str = DEFAULT_UPDATE_TEXT,
        update_sort: str = "",
        update_skip: str = "",
        update_limit: str = "",
        update_preview: dict[str, Any] | None = None,
        update_result: dict[str, Any] | None = None,
    ) -> HTMLResponse:
        service, refusal = await self.reach(request, collection)
        if service is None:
            return refusal
        await self.state.saved_store(request).refresh()
        collection_names = sorted(await service.collection_names())
        fallback_collection = (
            collection
            if collection is not None
            else (
                selected_collection
                or (collection_names[0] if collection_names else "")
            )
        )
        can_update = bool(fallback_collection) and (
            Right.EDIT in service.rights(fallback_collection)
        )
        if qmode == "update" and not can_update:
            return await self.render(
                request,
                "error.html",
                status=403,
                heading="Update is not allowed",
                message="You do not have write permission on this collection.",
            )
        known = len(problems)
        if qmode == "update":
            ran = Ran()
        else:
            ran = await self.execute(
                service,
                text,
                mode,
                run,
                problems,
                default_collection=fallback_collection,
                qmode=qmode,
                sort_text=sort_text,
                skip_text=skip_text,
                limit_text=limit_text,
            )
        if len(problems) > known and status == 200:
            status = 400  # the query could not run: the answer says so
        base = (
            f"/c/{quote(collection, safe='')}/query"
            if collection is not None
            else "/query"
        )
        look = self.look(ran, mode, problems)
        side = (
            await self.profile_of(service, ran.parsed, profile)
            if ran.parsed is not None
            else {"common": None, "spread": None, "pick": True}
        )
        extra: dict[str, Any] = {}
        if collection is not None:
            extra = {
                "tab": "query",
                "tabs": tab_links(request, collection),
                "estimated": await service.estimated_count(collection),
            }
        active_collection = collection
        if (
            active_collection is None
            and isinstance(ran.parsed, dict)
            and isinstance(ran.parsed.get("collection"), str)
            and ran.parsed["collection"]
        ):
            active_collection = ran.parsed["collection"]
        if active_collection is None:
            active_collection = fallback_collection
        can_update = bool(active_collection) and (
            Right.EDIT in service.rights(active_collection)
        )
        active_field_items: list[dict[str, str]] = []
        writable_field_items: list[dict[str, str]] = []
        if active_collection:
            try:
                root = service.declared(active_collection).root
                active_field_items = field_completion_items(root)
                writable_field_items = field_completion_items(
                    root, writable_only=True
                )
            except (AccessError, PyMongoError):
                active_field_items = []
                writable_field_items = []
        find_completions_json = json.dumps(
            {
                "context": "find",
                "fields": active_field_items,
                "operators": list(FIND_OPERATORS),
            }
        )
        aggregate_completions_json = json.dumps(
            {
                "context": "aggregate",
                "stages": list(AGGREGATE_STAGES),
                "accumulators": list(AGGREGATE_ACCUMULATORS),
                "expressions": list(AGGREGATE_EXPRESSIONS),
                "operators": list(FIND_OPERATORS),
                "fields": active_field_items,
                "field_refs": [
                    {
                        "label": f"${item['label']}",
                        "kind": "field",
                        "detail": item["detail"],
                    }
                    for item in active_field_items
                ],
            }
        )
        query_completions_json = (
            find_completions_json
            if qmode == "find"
            else aggregate_completions_json
        )
        update_completions_json = json.dumps(
            {
                "context": "update",
                "operators": list(UPDATE_OPERATOR_ITEMS),
                "fields": writable_field_items,
            }
        )
        if view in RESULT_VIEWS:
            result_view = view
        elif (
            ran.checked is not None
            and ran.checked.show
            and ran.checked.show.get("as") == "table"
        ):
            result_view = "table"
        else:
            result_view = "list"
        cards = (
            [
                {"node": outline(document)}
                for document in ran.result.page.documents
                if isinstance(document, dict)
            ]
            if ran.result is not None
            and mode != "plan"
            and result_view in ("list", "json")
            else []
        )
        view_params: list[tuple[str, str]] = [("qmode", qmode)]
        if collection is None and active_collection:
            view_params.append(("from", active_collection))
        view_params.append(("q", text))
        if qmode == "find":
            if sort_text:
                view_params.append(("sort", sort_text))
            if skip_text and skip_text != "0":
                view_params.append(("skip", skip_text))
            if limit_text:
                view_params.append(("limit", limit_text))
        if mode == "plan":
            view_params.append(("mode", "plan"))
        if profile:
            view_params.append(("profile", profile))
        view_urls = {
            choice: link(request, base, [*view_params, ("view", choice)])
            for choice in RESULT_VIEWS
        }
        mode_base_params: list[tuple[str, str]] = (
            [("from", active_collection)]
            if collection is None and active_collection
            else []
        )
        mode_urls = {
            choice: link(
                request, base, [*mode_base_params, ("qmode", choice)]
            )
            for choice in QUERY_MODES
        }
        explain_stats = (
            ran.result.explain
            if ran.result is not None and mode == "plan"
            else None
        )
        explain_efficiency: str | None = None
        explain_raw_highlighted: Markup | None = None
        if explain_stats is not None:
            if (
                explain_stats.docs_examined is not None
                and explain_stats.docs_examined > 0
                and explain_stats.n_returned is not None
            ):
                pct = min(
                    100,
                    round(
                        explain_stats.n_returned
                        / explain_stats.docs_examined
                        * 100
                    ),
                )
                explain_efficiency = f"{pct}%"
            explain_raw_highlighted = highlight_json(
                json.dumps(
                    to_ejson(dict(explain_stats.raw)),
                    indent=2,
                    ensure_ascii=False,
                )
            )
        return await self.render(
            request,
            "query.html",
            status=status,
            collection=collection,
            collection_names=collection_names,
            selected_collection=active_collection,
            qmode=qmode,
            mode_urls=mode_urls,
            can_update=can_update,
            text=text,
            highlighted_text=highlight_json(text),
            sort_text=sort_text,
            skip_value=skip_text,
            limit_value=limit_text,
            update_filter=update_filter,
            highlighted_update_filter=highlight_json(update_filter),
            update_text=update_text,
            highlighted_update_text=highlight_json(update_text),
            update_sort=update_sort,
            update_skip=update_skip,
            update_limit=update_limit,
            update_url=link(request, base + "/update"),
            update_preview=update_preview,
            update_result=update_result,
            find_completions_json=find_completions_json,
            query_completions_json=query_completions_json,
            update_completions_json=update_completions_json,
            mode=mode,
            result_view=result_view,
            view_urls=view_urls,
            cards=cards,
            summary_of=summary_of,
            result=ran.result,
            explain=explain_stats,
            explain_efficiency=explain_efficiency,
            explain_raw_highlighted=explain_raw_highlighted,
            columns=ran.columns,
            seconds=f"{ran.seconds:.2f}",
            problems=problems,
            saved=await self.saved_list(request, base, service),
            saved_persistent=self.state.saved_store(request).backing
            is not None,
            save_url=link(request, base + "/save"),
            delete_url=link(request, base + "/delete"),
            side=side,
            profile=profile or "",
            database=service.database.name,
            **look,
            **extra,
        )

    async def start(
        self,
        request: Request,
        collection: str | None,
        q: str | None,
        mode: str,
        use: str | None,
        profile: str | None,
        first: str | None,
        view: str | None = None,
        qmode: str | None = None,
        sort: str | None = None,
        skip: str | None = None,
        limit: str | None = None,
    ) -> Any:
        problems: list[str] = []
        service = await self.state.ensure(request)
        if collection is None and first is None:
            names = (
                sorted(await service.collection_names())
                if service is not None
                else []
            )
            first = names[0] if names else ""
        resolved_qmode = detect_query_mode(qmode, q, use)
        text = (
            q
            if q is not None
            else self.default_query(
                collection or first or "", qmode=resolved_qmode
            )
        )
        if use:
            try:
                store = self.state.saved_store(request)
                await store.refresh()
                text = compact_query(
                    store.get(
                        use,
                        **reader_of(request, await open_names(service)),
                    )
                )
            except (MalformedQueryError, CollectionNotFoundError) as error:
                problems.append(describe_query_error(error))
        return await self.show(
            request,
            collection,
            text=text,
            mode="plan" if mode == "plan" else "run",
            problems=problems,
            run=(q is not None or bool(use and not problems))
            and resolved_qmode != "update",
            profile=profile,
            selected_collection=first,
            view=view,
            qmode=resolved_qmode,
            sort_text=sort or "",
            skip_text=skip if skip is not None else "0",
            limit_text=limit if limit is not None else str(DEFAULT_FIND_LIMIT),
        )

    async def query_home(
        self,
        request: Request,
        q: str | None = None,
        mode: str = "run",
        use: str | None = None,
        profile: str | None = None,
        first: Annotated[str | None, Query(alias="from")] = None,
        view: str | None = None,
        qmode: str | None = None,
        sort: str | None = None,
        skip: str | None = None,
        limit: str | None = None,
    ) -> Any:
        return await self.start(
            request,
            None,
            q,
            mode,
            use,
            profile,
            first,
            view,
            qmode,
            sort,
            skip,
            limit,
        )

    async def query_page(
        self,
        request: Request,
        collection: str,
        q: str | None = None,
        mode: str = "run",
        use: str | None = None,
        profile: str | None = None,
        view: str | None = None,
        qmode: str | None = None,
        sort: str | None = None,
        skip: str | None = None,
        limit: str | None = None,
    ) -> Any:
        return await self.start(
            request,
            collection,
            q,
            mode,
            use,
            profile,
            None,
            view,
            qmode,
            sort,
            skip,
            limit,
        )

    async def run_update(
        self,
        request: Request,
        collection: str | None,
        filter_text: str,
        update_text: str,
        action: str,
        *,
        selected_collection: str | None = None,
        sort_text: str = "",
        skip_text: str = "",
        limit_text: str = "",
    ) -> Any:
        service, refusal = await self.reach(request, collection)
        if service is None:
            return refusal
        collection_names = sorted(await service.collection_names())
        target = (
            collection
            if collection is not None
            else (
                selected_collection
                or (collection_names[0] if collection_names else "")
            )
        )
        if not target or Right.EDIT not in service.rights(target):
            return await self.render(
                request,
                "error.html",
                status=403,
                heading="Update is not allowed",
                message="You do not have write permission on this collection.",
            )
        problems: list[str] = []
        preview_data: dict[str, Any] | None = None
        result_data: dict[str, Any] | None = None
        status = 200
        try:
            filter_obj = (
                _loads_json(filter_text) if filter_text.strip() else {}
            )
            if not isinstance(filter_obj, dict):
                raise MalformedQueryError(
                    "Filter must be a JSON object",
                    hint='For example {"status": "pending"}.',
                )
            update_obj = (
                _loads_json(update_text) if update_text.strip() else {}
            )
            if not isinstance(update_obj, dict):
                raise MalformedQueryError(
                    "Update must be a JSON object of update operators",
                    hint='For example {"$set": {"status": "shipped"}}.',
                )
            sort_obj = _parse_sort_json(sort_text)
            skip_val = _parse_skip_int(skip_text)
            limit_val = _parse_limit_int(limit_text, default=None)
            dry_run = action != "run"
            outcome = await service.validated_update(
                target,
                filter_obj,
                update_obj,
                many=True,
                dry_run=dry_run,
                sort=sort_obj,
                skip=skip_val,
                limit=limit_val,
            )
            sample_ids = [str(item) for item in outcome.ids[:10]]
            if dry_run:
                preview_data = {
                    "matched": outcome.matched,
                    "ids": sample_ids,
                    "more": max(0, outcome.matched - len(sample_ids)),
                    "warnings": outcome.warnings,
                }
            else:
                result_data = {
                    "matched": outcome.matched,
                    "affected": outcome.affected,
                    "ids": sample_ids,
                    "notes": outcome.notes,
                    "warnings": outcome.warnings,
                }
        except json.JSONDecodeError as error:
            problems.append(f"Invalid JSON: {error.msg}")
            status = 400
        except (
            AccessError,
            StateError,
            MalformedQueryError,
            PyMongoError,
        ) as error:
            problems.append(describe_query_error(error))
            status = 400
        return await self.show(
            request,
            collection,
            text=self.default_query(target, qmode="find"),
            mode="run",
            problems=problems,
            run=False,
            status=status,
            selected_collection=target,
            qmode="update",
            update_filter=filter_text,
            update_text=update_text,
            update_sort=sort_text,
            update_skip=skip_text,
            update_limit=limit_text,
            update_preview=preview_data,
            update_result=result_data,
        )

    async def update(
        self,
        request: Request,
        collection: str,
        filter_text: Annotated[str, Form(alias="filter")] = "{}",
        update_text: Annotated[str, Form(alias="update")] = '{"$set": {}}',
        action: Annotated[str, Form()] = "preview",
        sort_text: Annotated[str, Form(alias="sort")] = "",
        skip_text: Annotated[str, Form(alias="skip")] = "",
        limit_text: Annotated[str, Form(alias="limit")] = "",
    ) -> Any:
        return await self.run_update(
            request,
            collection,
            filter_text,
            update_text,
            action,
            sort_text=sort_text,
            skip_text=skip_text,
            limit_text=limit_text,
        )

    async def update_home(
        self,
        request: Request,
        filter_text: Annotated[str, Form(alias="filter")] = "{}",
        update_text: Annotated[str, Form(alias="update")] = '{"$set": {}}',
        action: Annotated[str, Form()] = "preview",
        from_collection: Annotated[str | None, Form(alias="from")] = None,
        sort_text: Annotated[str, Form(alias="sort")] = "",
        skip_text: Annotated[str, Form(alias="skip")] = "",
        limit_text: Annotated[str, Form(alias="limit")] = "",
    ) -> Any:
        return await self.run_update(
            request,
            None,
            filter_text,
            update_text,
            action,
            selected_collection=from_collection,
            sort_text=sort_text,
            skip_text=skip_text,
            limit_text=limit_text,
        )

    async def save_it(
        self,
        request: Request,
        collection: str | None,
        q: str,
        name: str,
        description: str,
        *,
        selected_collection: str | None = None,
    ) -> Any:
        problems: list[str] = []
        base = (
            f"/c/{quote(collection, safe='')}/query"
            if collection is not None
            else "/query"
        )
        service, refusal = await self.reach(request, collection)
        if service is None:
            return refusal
        try:
            ran = Ran()
            # the same checks as a run: JSON, a query object, the collections
            # this person may open (a token with a list, a role), no write stage,
            # and Query right on the target collection (shared with MCP)
            await self.validate(
                service,
                q,
                ran,
                default_collection=collection or selected_collection,
            )
            service.require_query(ran.checked.collection, ran.checked.reads)
            opened = await open_names(service)
            store = self.state.saved_store(request)
            keeper = keeper_of(request, opened)
            await service.save_saved_query(
                store,
                name=name.strip(),
                query=ran.parsed,
                collection=ran.checked.collection,
                description=description or None,
                owner=keeper["user"],
                owner_name=keeper["owner_name"],
                on=opened,
            )
            await self.state.saved_changed()
        except json.JSONDecodeError as error:
            problems.append(f"The query is not valid JSON: {error.msg}")
        except (
            MalformedQueryError,
            CollectionNotFoundError,
            AccessError,
            JournalError,
        ) as error:
            problems.append(describe_query_error(error))
        else:
            return RedirectResponse(
                link(
                    request,
                    base,
                    [
                        (
                            "use",
                            saved_address(
                                store,
                                request,
                                name,
                                opened,
                            ),
                        )
                    ],
                ),
                status_code=303,
            )
        return await self.show(
            request,
            collection,
            text=q,
            mode="run",
            problems=problems,
            run=False,
            status=400,
            selected_collection=selected_collection,
        )

    async def delete_it(
        self, request: Request, collection: str | None, name: str
    ) -> Any:
        problems: list[str] = []
        base = (
            f"/c/{quote(collection, safe='')}/query"
            if collection is not None
            else "/query"
        )
        service, refusal = await self.reach(request, collection)
        if service is None:
            return refusal
        try:
            opened = await open_names(service)
            reader = reader_of(request, opened)
            await service.delete_saved_query(
                self.state.saved_store(request),
                name=name,
                owner=reader["user"],
                admin=reader["admin"],
                on=opened,
            )
            await self.state.saved_changed()
        except (
            MalformedQueryError,
            CollectionNotFoundError,
            JournalError,
        ) as error:
            problems.append(describe_query_error(error))
        else:
            return RedirectResponse(link(request, base), status_code=303)
        return await self.show(
            request,
            collection,
            text=self.default_query(collection or ""),
            mode="run",
            problems=problems,
            run=False,
            status=400,
        )

    async def save(
        self,
        request: Request,
        collection: str,
        q: Annotated[str, Form()],
        name: Annotated[str, Form()],
        description: Annotated[str, Form()] = "",
    ) -> Any:
        return await self.save_it(request, collection, q, name, description)

    async def save_home(
        self,
        request: Request,
        q: Annotated[str, Form()],
        name: Annotated[str, Form()],
        description: Annotated[str, Form()] = "",
        from_collection: Annotated[str | None, Form(alias="from")] = None,
    ) -> Any:
        return await self.save_it(
            request,
            None,
            q,
            name,
            description,
            selected_collection=from_collection,
        )

    async def delete(
        self, request: Request, collection: str, name: Annotated[str, Form()]
    ) -> Any:
        return await self.delete_it(request, collection, name)

    async def delete_home(
        self, request: Request, name: Annotated[str, Form()]
    ) -> Any:
        return await self.delete_it(request, None, name)


def add_query_routes(app: FastAPI, state: AdminState, render: Render) -> None:
    pages = QueryPages(state, render)
    app.get("/query", response_class=HTMLResponse, response_model=None)(
        pages.query_home
    )
    app.get(
        "/c/{collection}/query",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.query_page)
    app.post(
        "/c/{collection}/query/save",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.save)
    app.post("/query/save", response_class=HTMLResponse, response_model=None)(
        pages.save_home
    )
    app.post(
        "/c/{collection}/query/delete",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.delete)
    app.post(
        "/query/delete", response_class=HTMLResponse, response_model=None
    )(pages.delete_home)
    app.post(
        "/c/{collection}/query/update",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.update)
    app.post(
        "/query/update",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.update_home)

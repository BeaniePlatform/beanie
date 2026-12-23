"""
Pages that explain a collection: its schema, its indexes and the statistics
of one field.

The schema is the one the model declares, with the indexes the server has.
Statistics are computed by the server with ordinary aggregations through the
data service, so limits and privileges apply.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from pymongo.errors import PyMongoError

from beanie._cells import describe
from beanie._time import utcnow
from beanie.exceptions import AccessError
from beanie.platform.access import describe_error
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import (
    SchemaRow,
    field_paths,
    flatten_fields,
    reference_target,
    type_label,
    type_name,
)
from beanie.platform.admin._common import (
    Render,
    capped,
    link,
    opener,
    tab_links,
)
from beanie.platform.admin._field_stats import (
    FieldDistribution,
    compute_field_distribution,
    compute_stats,
)
from beanie.platform.introspection._codegen import generate_source
from beanie.platform.introspection._ir import (
    CollectionSchema,
    DatabaseSchema,
    ServerInfo,
)

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

log = logging.getLogger("beanie.platform.admin")

SHARE_SAMPLE = 5_000
SHARE_FIELDS = 15
SAFE_FIELD = re.compile(r"[A-Za-z0-9_.\-]+")
MAX_FIELD_PATH_LEN = 256


def is_valid_field_path(path: str) -> bool:
    """Whether `path` is a safe dotted field path (non-empty, ASCII, no `$`,
    no empty dot segments)."""
    if (
        not path
        or len(path) > MAX_FIELD_PATH_LEN
        or not SAFE_FIELD.fullmatch(path)
    ):
        return False
    parts = path.split(".")
    return all(part and not part.startswith("$") for part in parts)


def model_code(schema: CollectionSchema, database: str) -> str:
    """The Beanie model of one collection, or why it cannot be made."""
    whole = DatabaseSchema(
        database=database,
        generated_at=utcnow().isoformat(),
        server=ServerInfo(version="", is_atlas=False, topology=""),
        collections=(schema,),
    )
    try:
        return generate_source(whole)
    except Exception as error:
        log.exception("the model of %s could not be generated", schema.name)
        return f"# the model could not be generated: {type(error).__name__}"


def index_keys(keys: tuple[tuple[str, str | int], ...]) -> str:
    def direction(value: str | int) -> str:
        return (
            {1: "asc", -1: "desc"}.get(value, str(value))
            if not isinstance(value, str)
            else value
        )

    return ", ".join(f"{name} {direction(way)}" for name, way in keys)


def segment_class(bson_type: str, *, odd: bool = False) -> str:
    """The colour of a part of the bar of types: by family, amber if odd."""
    if odd:
        return "seg-odd"
    if bson_type == "string":
        return "seg-string"
    if bson_type in ("int", "long", "double", "decimal", "date", "objectId"):
        return "seg-number"
    return "seg-other"


TAG_CLASSES = {
    "required": "required",
    "mixed types": "mixed",
    "nullable": "nullable",
    "sensitive": "sensitive",
    "rare": "rare",
    "link": "link",
}


def percent(share: float) -> str:
    return f"{share * 100:.1f}%"


def index_notes(indexes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each index with a short sentence about how it is used."""
    total = sum(i["ops"] or 0 for i in indexes if i["name"] != "_id_")
    busiest = max(
        (i for i in indexes if i["name"] != "_id_" and i["ops"]),
        key=lambda i: i["ops"],
        default=None,
    )
    notes = []
    for item in indexes:
        if item["name"] == "_id_":
            note, tone = "primary key", "muted"
        elif item["ops"] is None:
            note, tone = "how it is used is not known", "muted"
        elif item["ops"] == 0:
            note, tone = (
                "not used since the server started: candidate to drop",
                "warn",
            )
        else:
            note = f"used by {item['ops'] / total * 100:.0f}% of recent reads"
            tone = "accent" if item is busiest else "muted"
        notes.append({**item, "note": note, "tone": tone})
    return notes


class SchemaPages:
    """The handlers of these pages, one method each."""

    def __init__(self, state: AdminState, render: Render) -> None:
        self.state = state
        self.render = render
        self.open_collection = opener(state, render)

    async def index_rows(
        self, service: DataService, collection: str, schema: CollectionSchema
    ) -> tuple[list[dict[str, Any]], str | None]:
        """The indexes of a collection with how often each one is used."""
        indexes: list[dict[str, Any]] = []
        usage_note = None
        usage: dict[str, tuple[int, Any]] = {}
        try:
            usage = await service.index_usage(collection)
        except (AccessError, PyMongoError):
            usage_note = (
                "How often the indexes are used is not available to this "
                "database user."
            )
        for spec in schema.indexes:
            ops, since = usage.get(spec.name, (None, None))
            unused = ops == 0 and spec.name != "_id_"
            indexes.append(
                {
                    "name": spec.name,
                    "columns": index_keys(spec.keys),
                    "flags": [
                        flag
                        for flag, on in (
                            ("unique", spec.unique),
                            ("sparse", spec.sparse),
                            (
                                f"expires after {spec.expire_after_seconds} s",
                                spec.expire_after_seconds is not None,
                            ),
                            ("partial", spec.partial_filter is not None),
                        )
                        if on
                    ],
                    "ops": ops,
                    "since": (
                        describe(since).text if since is not None else None
                    ),
                    "unused": unused,
                }
            )
        return indexes, usage_note

    async def type_shares(
        self, service: DataService, collection: str, path: str
    ) -> list[tuple[str, float]] | None:
        """What share of the documents holds each type in a field, or None."""
        try:
            found = await service.aggregate(
                collection,
                [
                    {"$limit": SHARE_SAMPLE},
                    {
                        "$group": {
                            "_id": {"$type": f"${path}"},
                            "n": {"$sum": 1},
                        }
                    },
                ],
                limit=capped(service, 30),
            )
        except (AccessError, PyMongoError):
            return None
        counts = {
            str(e["_id"]): int(e["n"])
            for e in found.documents
            if e["_id"] != "missing"
        }
        whole = sum(counts.values())
        if not whole:
            return None
        return sorted(
            ((kind, n / whole) for kind, n in counts.items()),
            key=lambda pair: (-pair[1], pair[0] == "null", pair[0]),
        )

    async def in_document_order(
        self, service: DataService, collection: str, rows: list[SchemaRow]
    ) -> list[SchemaRow]:
        """The top level fields in the order the first document keeps them."""
        try:
            found = await service.find(collection, {}, limit=1)
        except (AccessError, PyMongoError):
            return rows
        if not found.documents:
            return rows
        order = {key: i for i, key in enumerate(found.documents[0])}
        groups: list[list[SchemaRow]] = []
        for row in rows:
            if row.depth == 0 or not groups:
                groups.append([row])
            else:
                groups[-1].append(row)
        groups.sort(key=lambda g: order.get(g[0].path, len(order)))
        return [row for group in groups for row in group]

    async def schema_rows(
        self,
        service: DataService,
        collection: str,
        rows: list[SchemaRow],
        known: set[str],
        schema: CollectionSchema,
    ) -> list[dict[str, Any]]:
        shown: list[dict[str, Any]] = []
        looked = 0
        for row in rows:
            shares = None
            several = len(row.types) > 1 or row.nullable
            if several and not row.in_array and looked < SHARE_FIELDS:
                looked += 1
                shares = await self.type_shares(service, collection, row.path)
            segments: list[dict[str, str]] = []
            if shares:
                top = shares[0][0]
                for kind, share in shares:
                    odd = bool(row.mixed) and kind != top and kind != "null"
                    segments.append(
                        {
                            "css": segment_class(kind, odd=odd),
                            "width": f"{share * 100:.1f}",
                        }
                    )
                text = " · ".join(
                    f"{type_name(kind)} {percent(share)}"
                    for kind, share in shares
                )
            else:
                text = " or ".join(row.types)
                first = row.types[0] if row.types else ""
                word = first.split(" ")[0]
                family = {"Decimal128": "decimal", "ObjectId": "objectId"}.get(
                    word, word
                )
                segments.append({"css": segment_class(family), "width": "100"})
            points = row.link or (
                reference_target(schema.root, row.path, known)
                if "ObjectId" in row.types and row.path != "_id"
                else None
            )
            tags = list(row.tags)
            if points:
                tags.append("link")
            shown.append(
                {
                    "path": row.path,
                    "depth": min(row.depth, 4),
                    "types": text,
                    "segments": segments,
                    "present": f"{row.present * 100:.0f}%",
                    "shares": shares,
                    "tags": [
                        {"text": t, "css": TAG_CLASSES.get(t, "rare")}
                        for t in tags
                    ],
                }
            )
        return shown

    # ---------------------------------------------------------------- schema

    async def schema_page(
        self,
        request: Request,
        collection: str,
    ) -> Any:
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        problems: list[str] = []
        schema: CollectionSchema | None = None
        try:
            schema = await service.schema(collection)
        except (AccessError, PyMongoError) as problem:
            problems.append(describe_error(problem))
        shown: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        side_indexes: list[dict[str, Any]] = []
        code = ""
        if schema is not None:
            rows = flatten_fields(schema.root)
            if not any(r.path == "_id" for r in rows):
                rows.insert(
                    0,
                    SchemaRow(
                        "_id",
                        0,
                        tuple(type_label(t) for t in schema.id_type),
                        1.0,
                        ("required",),
                    ),
                )
            rows = await self.in_document_order(service, collection, rows)
            known = set(await service.collection_names())
            shown = await self.schema_rows(
                service, collection, rows, known, schema
            )
            by_path = {entry["path"]: entry for entry in shown}
            for row in rows:
                if not row.mixed:
                    continue
                shares = by_path[row.path]["shares"] or []
                counted = [(k, v) for k, v in shares if k != "null"]
                top = counted[0][0] if counted else ""
                words = {2: "two", 3: "three", 4: "four"}
                parts = [
                    f"{type_name(kind)} in {percent(share)}"
                    + (" of the documents" if index == 0 else "")
                    for index, (kind, share) in enumerate(counted)
                ]
                text = (
                    (
                        f"{row.path} has {words.get(len(counted), len(counted))} "
                        f"types: "
                        + ", ".join(parts[:-1])
                        + (" and " if len(parts) > 1 else "")
                        + parts[-1]
                        + ". Values stored in the wrong type can give wrong sums "
                        "and sorts."
                    )
                    if counted
                    else (
                        f"{row.path} holds several types: "
                        + ", ".join(type_name(k) for k in row.mixed)
                        + ". Values stored in the wrong type can give wrong sums "
                        "and sorts."
                    )
                )
                odd = [k for k in row.mixed if k != top] or list(row.mixed)
                head, _, rest = text.partition(": ")
                warnings.append(
                    {
                        "path": row.path,
                        "head": head + ":",
                        "text": rest,
                        "links": [
                            (
                                "Show those documents"
                                if len(odd) == 1
                                else f"Show the {type_name(kind)} ones",
                                link(
                                    request,
                                    f"/c/{quote(collection, safe='')}",
                                    [
                                        (
                                            "raw",
                                            json.dumps(
                                                {row.path: {"$type": kind}}
                                            ),
                                        )
                                    ],
                                ),
                            )
                            for kind in odd
                        ],
                    }
                )
            code = model_code(schema, service.database.name)
            raw_indexes, _ = await self.index_rows(service, collection, schema)
            side_indexes = index_notes(raw_indexes)
        dist_base = f"/c/{quote(collection, safe='')}/schema/field"
        for entry in shown:
            entry["dist_url"] = link(
                request, dist_base, [("path", entry["path"])]
            )
        return await self.render(
            request,
            "schema.html",
            collection=collection,
            tab="schema",
            tabs=tab_links(request, collection),
            estimated=await service.estimated_count(collection),
            rows=shown,
            warnings=warnings,
            side_indexes=side_indexes,
            notes=list(schema.notes) if schema is not None else [],
            problems=problems,
            code=code,
            database=service.database.name,
        )

    # ------------------------------------------------- inline field distribution

    async def field_distribution_page(
        self, request: Request, collection: str, path: str = ""
    ) -> Any:
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        try:
            service.declared(collection)
        except AccessError as problem:
            return await self.render(
                request,
                "_schema_field_drawer.html",
                fragment=True,
                status=403,
                collection=collection,
                field=path,
                dist=None,
                problem=describe_error(problem),
            )
        if not is_valid_field_path(path):
            return await self.render(
                request,
                "_schema_field_drawer.html",
                fragment=True,
                status=400,
                collection=collection,
                field=path,
                dist=None,
                problem="Invalid field path.",
            )
        dist: FieldDistribution | None = None
        problem_text: str | None = None
        try:
            dist = await compute_field_distribution(service, collection, path)
        except (AccessError, PyMongoError) as problem:
            problem_text = describe_error(problem)
        return await self.render(
            request,
            "_schema_field_drawer.html",
            fragment=True,
            collection=collection,
            field=path,
            dist=dist,
            problem=problem_text,
        )

    # --------------------------------------------------------------- indexes

    async def indexes_page(self, request: Request, collection: str) -> Any:
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        problems: list[str] = []
        try:
            schema = await service.schema(collection)
        except (AccessError, PyMongoError) as problem:
            schema = None
            problems.append(describe_error(problem))
        indexes, usage_note = (
            await self.index_rows(service, collection, schema)
            if schema is not None
            else ([], None)
        )
        return await self.render(
            request,
            "indexes.html",
            collection=collection,
            tab="indexes",
            tabs=tab_links(request, collection),
            estimated=await service.estimated_count(collection),
            indexes=indexes,
            problems=problems,
            usage_note=usage_note,
            database=service.database.name,
        )

    # ------------------------------------------------------------ statistics

    async def stats_page(
        self, request: Request, collection: str, field: str | None = None
    ) -> Any:
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return refusal
        problems: list[str] = []
        try:
            schema = service.declared(collection)
        except AccessError as problem:
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="The collection cannot be read",
                message=describe_error(problem),
            )
        choices = field_paths(schema.root)
        result: dict[str, Any] | None = None
        if field:
            if field not in choices or not SAFE_FIELD.fullmatch(field):
                problems.append(
                    f"'{field}' is not a field of {collection} that can be "
                    "looked at"
                )
            else:
                try:
                    result = await compute_stats(service, collection, field)
                except (AccessError, PyMongoError) as problem:
                    problems.append(describe_error(problem))
        return await self.render(
            request,
            "stats.html",
            collection=collection,
            tab="stats",
            tabs=tab_links(request, collection),
            estimated=await service.estimated_count(collection),
            field=field or "",
            choices=choices,
            result=result,
            problems=problems,
            database=service.database.name,
        )


def add_schema_routes(
    app: FastAPI,
    state: AdminState,
    render: Render,
) -> None:
    pages = SchemaPages(state, render)
    app.get(
        "/c/{collection}/schema",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.schema_page)
    app.get(
        "/c/{collection}/schema/field",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.field_distribution_page)
    app.get(
        "/c/{collection}/indexes",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.indexes_page)
    app.get(
        "/c/{collection}/stats",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.stats_page)

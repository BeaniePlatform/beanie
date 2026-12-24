"""
Inspecting a live database: collection kinds, options, indexes, validators and
inferred shapes, assembled into IR.

Everything here is read-only. The schema of a collection comes from, in
order: its `$jsonSchema` validator (unless `use_validator=False`), then the
documents themselves. A failure on one collection is reported on that
collection and never aborts the rest of the database.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure, PyMongoError

from beanie._codec.ejson import to_ejson
from beanie._odm.utils.error_text import scrub_uri as scrub
from beanie._rights_patterns import Matcher
from beanie.exceptions import IntrospectionError, SampleOptionsError
from beanie.platform.introspection._heuristics import (
    mark_sensitive,
    redact_metadata,
)
from beanie.platform.introspection._index_options import index_options
from beanie.platform.introspection._infer import (
    CollectionAccumulator,
    InferConfig,
)
from beanie.platform.introspection._ir import (
    CollectionKind,
    CollectionSchema,
    DatabaseSchema,
    DiscriminatorHint,
    IndexSpec,
    ObjectType,
    SampleStats,
    SearchIndexSpec,
    ServerInfo,
    Source,
    canonical_json,
    parse_kind,
)
from beanie.platform.introspection._sampler import DocumentScan, SampleOptions
from beanie.platform.introspection._select import select_collection_names
from beanie.platform.introspection._validators import (
    extract_json_schema,
    from_json_schema,
)

_NAMESPACE_NOT_FOUND = 26
_OPTIONS_NOT_IN_OPTIONS = frozenset({"validator", "viewOn"})
_SEARCH_UNSUPPORTED_CODES = frozenset({59, 115, 31082, 40324, 6047401})


_UNAUTHORIZED = 13
# the note of a collection whose indexes could not be read; the drift check
# leaves the indexes out when it is there
INDEXES_UNKNOWN_NOTE = (
    "the database user may not list indexes, so the indexes "
    "of this collection are not known"
)
OPTIONS_UNKNOWN_NOTE = (
    "the database user may not read collection options, so options and "
    "validator could not be read"
)
SEARCH_INDEXES_UNKNOWN_NOTE = (
    "the database user may not list search indexes, so the search indexes "
    "of this collection are not known"
)
SEARCH_INDEXES_UNSUPPORTED_NOTE = (
    "search indexes are not supported on this server"
)


@dataclass(frozen=True, slots=True)
class _SchemaResult:
    source: Source
    root: ObjectType
    id_type: tuple[Any, ...]
    stats: SampleStats | None = None
    discriminator: DiscriminatorHint | None = None


def _to_json(value: Any) -> str:
    """Canonical JSON text for a value that may hold BSON types."""
    return canonical_json(to_ejson(value, typed=True))


async def _collection_info(
    database: AsyncDatabase, name: str, notes: list[str] | None = None
) -> dict[str, Any] | None:
    try:
        cursor = await database.list_collections(filter={"name": name})
    except OperationFailure as error:
        if error.code != _UNAUTHORIZED:
            raise
        if notes is not None:
            notes.append(OPTIONS_UNKNOWN_NOTE)
        # A user without the listCollections privilege on the database may
        # still list the collections they have rights on, by name and type.
        cursor = await database.list_collections(
            filter={"name": name}, nameOnly=True, authorizedCollections=True
        )
    async for info in cursor:
        return dict(info)
    return None


async def _gridfs_kind(
    database: AsyncDatabase, name: str
) -> CollectionKind | None:
    for suffix, sibling, kind in (
        (".files", ".chunks", "gridfs_files"),
        (".chunks", ".files", "gridfs_chunks"),
    ):
        if name.endswith(suffix) and len(name) > len(suffix):
            other = name[: -len(suffix)] + sibling
            if await database.list_collection_names(
                filter={"name": other}, authorizedCollections=True
            ):
                return parse_kind(kind)
    return None


_INDEX_PAYLOAD_HINT = (
    "Expected a MongoDB index specification mapping with string 'name' "
    "and mapping 'key' from list_indexes()."
)


def _require_index_key(index: Mapping[str, Any]) -> Mapping[str, Any]:
    key = index.get("key")
    if not isinstance(key, Mapping):
        raise IntrospectionError(
            "index specification is missing a mapping 'key'",
            hint=_INDEX_PAYLOAD_HINT,
        )
    return key


def _with_text_key(index: dict[str, Any]) -> dict[str, Any]:
    """The server names a text index by `_fts`; its fields are the weights."""
    key = _require_index_key(index)
    if "_fts" not in key:
        return index
    return {
        **index,
        "key": {name: "text" for name in index.get("weights", {})},
    }


def _index_keys(index: dict[str, Any]) -> tuple[tuple[str, str | int], ...]:
    key = _require_index_key(index)
    keys: list[tuple[str, str | int]] = []
    weights = sorted(index.get("weights", {}))
    for field, direction in key.items():
        if field == "_fts":
            keys.extend((name, "text") for name in weights)
        elif field == "_ftsx":
            continue
        elif isinstance(direction, str):
            keys.append((field, direction))
        else:
            keys.append((field, int(direction)))
    return tuple(keys)


def _index_from_raw(
    index: object, sensitive_names: Collection[str]
) -> IndexSpec:
    if not isinstance(index, Mapping):
        raise IntrospectionError(
            f"index specification must be a mapping, got {type(index).__name__}",
            hint=_INDEX_PAYLOAD_HINT,
        )
    name = index.get("name")
    if not isinstance(name, str):
        raise IntrospectionError(
            f"index specification is missing a string 'name', got {name!r}",
            hint=_INDEX_PAYLOAD_HINT,
        )
    entry = dict(index)
    return IndexSpec(
        name=name,
        keys=_index_keys(entry),
        unique=bool(entry.get("unique")),
        sparse=bool(entry.get("sparse")),
        expire_after_seconds=entry.get("expireAfterSeconds"),
        partial_filter=(
            _to_json(
                redact_metadata(
                    entry["partialFilterExpression"], sensitive_names
                )
            )
            if "partialFilterExpression" in entry
            else None
        ),
        collation=(
            _to_json(entry["collation"]) if "collation" in entry else None
        ),
        options=index_options(_with_text_key(entry)),
    )


async def _read_indexes(
    collection: Any,
    notes: list[str],
    sensitive_names: Collection[str] = (),
) -> tuple[IndexSpec, ...]:
    try:
        cursor = await collection.list_indexes()
        raw = [index async for index in cursor]
    except OperationFailure as error:
        if error.code == _NAMESPACE_NOT_FOUND:
            return ()
        if error.code == _UNAUTHORIZED:
            notes.append(INDEXES_UNKNOWN_NOTE)
            return ()
        raise
    return tuple(_index_from_raw(index, sensitive_names) for index in raw)


async def _read_search_indexes(
    collection: Any, notes: list[str] | None = None
) -> tuple[SearchIndexSpec, ...]:
    try:
        cursor = await collection.list_search_indexes()
        raw = [index async for index in cursor]
    except OperationFailure as error:
        if error.code == _NAMESPACE_NOT_FOUND:
            return ()
        if error.code == _UNAUTHORIZED:
            if notes is not None:
                notes.append(SEARCH_INDEXES_UNKNOWN_NOTE)
            return ()
        if error.code in _SEARCH_UNSUPPORTED_CODES:
            if notes is not None:
                notes.append(SEARCH_INDEXES_UNSUPPORTED_NOTE)
            return ()
        raise
    return tuple(
        SearchIndexSpec(
            name=index.get("name", ""),
            type=index.get("type", "search"),
            definition=_to_json(
                index.get("latestDefinition", index.get("definition", {}))
            ),
        )
        for index in raw
    )


def _kind(info: dict[str, Any] | None) -> CollectionKind:
    if info is None:
        return "collection"
    if info.get("type") == "view":
        return "view"
    if info.get("type") == "timeseries":
        return "timeseries"
    if info.get("options", {}).get("capped"):
        return "capped"
    return "collection"


def _from_validator(
    validator: dict[str, Any] | None,
    *,
    config: InferConfig,
    use_validator: bool,
    notes: list[str],
) -> _SchemaResult | None:
    if validator is None:
        return None
    json_schema = extract_json_schema(validator)
    if json_schema is None:
        if use_validator:
            notes.append(
                "the collection has a validator that is not a JSON Schema; "
                "field types were inferred from documents instead"
            )
        return None
    if not use_validator:
        return None
    try:
        shape = from_json_schema(json_schema)
    except IntrospectionError as error:
        notes.append(f"the validator could not be used: {error}")
        return None
    notes.extend(shape.notes)
    notes.append(
        "schema taken from the collection validator; no documents were read"
    )
    return _SchemaResult(
        source="validator",
        root=mark_sensitive(shape.root, config.sensitive_names),
        id_type=shape.id_type,
    )


async def _from_documents(
    collection: Any,
    *,
    options: SampleOptions,
    config: InferConfig,
    notes: list[str],
) -> _SchemaResult:
    scan = DocumentScan(collection, options)
    accumulator = CollectionAccumulator(config)
    async for document in scan:
        accumulator.add(document)
    inferred = accumulator.finalize(complete=scan.exhausted)
    notes.extend(inferred.notes)
    notes.extend(scan.notes)
    if not scan.exhausted:
        total = scan.stats.estimated_total
        notes.append(
            f"read {scan.stats.sampled} of about "
            f"{total if total is not None else 'an unknown number of'} "
            f"documents (strategy: {options.strategy}); fields are "
            "never marked required from a partial read"
        )
    return _SchemaResult(
        source="inferred",
        root=inferred.root,
        id_type=inferred.id_type,
        stats=scan.stats,
        discriminator=inferred.discriminator,
    )


async def inspect_collection(
    database: AsyncDatabase,
    name: str,
    *,
    options: SampleOptions | None = None,
    config: InferConfig | None = None,
    use_validator: bool = True,
) -> CollectionSchema:
    """Read one collection into IR. See the module docstring for the rules."""
    options = options or SampleOptions()
    config = config or InferConfig()
    notes: list[str] = []
    info = await _collection_info(database, name, notes)
    kind = _kind(info)
    if kind == "collection":
        kind = await _gridfs_kind(database, name) or kind
    collection = database[name]
    raw_options: dict[str, Any] = dict((info or {}).get("options", {}))
    view_of = raw_options.get("viewOn") if kind == "view" else None
    validator = raw_options.get("validator") or None
    options_json = {
        key: value
        for key, value in raw_options.items()
        if key not in _OPTIONS_NOT_IN_OPTIONS
    }

    if kind == "view":
        indexes: tuple[IndexSpec, ...] = ()
        search_indexes: tuple[SearchIndexSpec, ...] = ()
    else:
        indexes = await _read_indexes(
            collection, notes, config.sensitive_names
        )
        search_indexes = await _read_search_indexes(collection, notes)

    result = _from_validator(
        validator,
        config=config,
        use_validator=use_validator,
        notes=notes,
    )
    if result is None:
        result = await _from_documents(
            collection, options=options, config=config, notes=notes
        )

    redacted_validator = (
        _to_json(redact_metadata(validator, config.sensitive_names))
        if validator is not None
        else None
    )
    redacted_options = (
        _to_json(redact_metadata(options_json, config.sensitive_names))
        if options_json
        else None
    )
    return CollectionSchema(
        name=name,
        kind=kind,
        source=result.source,
        id_type=result.id_type,
        root=result.root,
        indexes=indexes,
        search_indexes=search_indexes,
        validator=redacted_validator,
        options=redacted_options,
        stats=result.stats,
        discriminator=result.discriminator,
        view_of=view_of,
        notes=tuple(sorted(set(notes))),
    )


async def _server_info(database: AsyncDatabase) -> ServerInfo:
    version = "unknown"
    with contextlib.suppress(OperationFailure):
        build = await database.command("buildInfo")
        version = str(build.get("version", "unknown"))
    hello: dict[str, Any] = {}
    with contextlib.suppress(OperationFailure):
        hello = await database.command("hello")
    if hello.get("msg") == "isdbgrid":
        topology = "sharded"
    elif "setName" in hello:
        topology = "replset"
    else:
        topology = "standalone"
    hosts = [hello.get("me", ""), *hello.get("hosts", [])]
    is_atlas = any("mongodb.net" in str(host) for host in hosts)
    return ServerInfo(version=version, is_atlas=is_atlas, topology=topology)


async def inspect_database(
    database: AsyncDatabase,
    *,
    only: Sequence[Matcher] | None = None,
    exclude: Sequence[Matcher] = (),
    options: SampleOptions | None = None,
    config: InferConfig | None = None,
    use_validator: bool = True,
    concurrency: int = 4,
    generated_at: str | None = None,
) -> DatabaseSchema:
    """Read every selected collection of a database into IR."""
    if concurrency < 1:
        raise SampleOptionsError(
            f"concurrency must be at least 1, got {concurrency}",
            hint="Pass a positive number, for example `concurrency=4`.",
        )
    names = select_collection_names(
        await database.list_collection_names(authorizedCollections=True),
        only,
        exclude,
    )
    limit = asyncio.Semaphore(concurrency)

    async def one(name: str) -> CollectionSchema:
        async with limit:
            try:
                return await inspect_collection(
                    database,
                    name,
                    options=options,
                    config=config,
                    use_validator=use_validator,
                )
            except (PyMongoError, IntrospectionError) as error:
                return CollectionSchema(
                    name=name,
                    kind="collection",
                    source="inferred",
                    id_type=(),
                    root=ObjectType(fields=()),
                    error=scrub(f"{type(error).__name__}: {error}"),
                )

    collections = await asyncio.gather(*(one(name) for name in names))
    if generated_at is None:
        generated_at = datetime.datetime.now(datetime.UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    return DatabaseSchema(
        database=database.name,
        generated_at=generated_at,
        server=await _server_info(database),
        collections=tuple(collections),
    )

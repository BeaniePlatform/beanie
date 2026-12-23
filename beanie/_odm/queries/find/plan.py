"""What a find query sends to the server, as a value.

`plan(query, purpose)` is a plain function: it reads the query and gives a
command, it sends nothing and does not wait. `run(plan, collection, session)`
sends the command. The choice between `find` and `aggregate` is
`FindMany._uses_pipeline`; `plan` decides by it which command a read is. The
callers read it too, only to know whether the text of the query must be
embedded first.

Supported purposes are `rows`, `count`, `exists`, `distinct` and `one`. The
public `to_pipeline()` and `explain()` of a find query read the plan of the
rows (`rows_stages`, `explain_document`).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    TypeAlias,
    get_args,
    overload,
)

from pymongo.collation import Collation
from pymongo.cursor_shared import CursorType

from beanie._odm.queries.commands import (
    AggregateCommand,
    ExplainVerbosity,
    FindCommand,
    run_aggregate,
    run_find,
)
from beanie._odm.utils.driver_options import (
    for_command,
    for_read_command,
    of_pipeline,
    wrapping_unknown_options,
)
from beanie._odm.utils.projection import get_projection
from beanie._odm.utils.raw_decode import raw_collection
from beanie.exceptions import QueryError

if TYPE_CHECKING:
    from pymongo.asynchronous.client_session import AsyncClientSession
    from pymongo.asynchronous.collection import AsyncCollection
    from pymongo.asynchronous.command_cursor import AsyncCommandCursor
    from pymongo.asynchronous.cursor import AsyncCursor

    from beanie._odm.queries.find.base import FindQuery
    from beanie._odm.queries.find.many import FindMany
    from beanie._odm.queries.find.one import FindOne

Purpose: TypeAlias = Literal["rows", "count", "exists", "distinct", "one"]


@dataclass(frozen=True)
class CountCommand:
    """The `count_documents` command of the driver: the number of rows that
    `filter` matches (with optional `skip` and `limit` in `options`), for a
    query that reads no link and has no search stage."""

    filter: dict[str, Any]
    options: dict[str, Any]


@dataclass(frozen=True)
class ExistsCommand:
    """A `find_one` of the id: whether a query that reads no link and has no
    search stage finds a row. The skip of the query is in the options when it
    is more than 0; the limit of a query never changes the answer."""

    filter: dict[str, Any]
    options: dict[str, Any]


@dataclass(frozen=True)
class DistinctCommand:
    """The `distinct` command of the server: the different values of `key` in
    the rows that `filter` matches, for a query that reads no link and has no
    search stage, or for a key that the server refuses (the filter then
    matches nothing, so that the server says why it refuses the key)."""

    key: str
    filter: dict[str, Any]
    options: dict[str, Any]


@dataclass(frozen=True)
class OneCommand:
    """A `find_one` of the driver: the plain read of a `find_one` query (with
    links it is read by the many query it hands over to)."""

    filter: dict[str, Any]
    projection: dict[str, Any] | None
    options: dict[str, Any]


RowsPlan: TypeAlias = FindCommand | AggregateCommand
CountPlan: TypeAlias = CountCommand | AggregateCommand
ExistsPlan: TypeAlias = ExistsCommand | AggregateCommand
DistinctPlan: TypeAlias = DistinctCommand | AggregateCommand
Plan: TypeAlias = RowsPlan | CountPlan | ExistsPlan | DistinctPlan | OneCommand


def _query_projection(query: "FindQuery[Any]") -> dict[str, Any] | None:
    """The MongoDB projection dict for `query`: raw projection when `.raw()`
    is active, otherwise the projection of `query.projection_model`."""
    if query.spec.raw:
        return (
            dict(query.spec.raw_projection)
            if query.spec.raw_projection is not None
            else None
        )
    return get_projection(query.projection_model)


@overload
def plan(query: "FindMany[Any]", purpose: Literal["rows"]) -> RowsPlan: ...
@overload
def plan(query: "FindQuery[Any]", purpose: Literal["count"]) -> CountPlan: ...
@overload
def plan(
    query: "FindQuery[Any]", purpose: Literal["exists"]
) -> ExistsPlan: ...
@overload
def plan(query: "FindOne[Any]", purpose: Literal["one"]) -> OneCommand: ...
@overload
def plan(
    query: "FindMany[Any]",
    purpose: Literal["distinct"],
    *,
    key: str,
    driver_options: Mapping[str, Any] | None = None,
) -> DistinctPlan: ...
def plan(
    query: Any,
    purpose: Purpose,
    *,
    key: str | None = None,
    driver_options: Mapping[str, Any] | None = None,
) -> Plan:
    """The command that `purpose` of `query` sends. The text of the query is
    already embedded (`resolve_query_text`)."""
    if purpose == "one":
        return _plan_one(query)
    if purpose == "count":
        return _plan_count(query)
    if purpose == "exists":
        return _plan_exists(query)
    if purpose == "distinct":
        return _plan_distinct(query, str(key), driver_options or {})
    if query._uses_pipeline:
        options = for_read_command(query.pymongo_kwargs, aggregate=True)
        return AggregateCommand(stages=rows_stages(query), options=options)
    return FindCommand(
        filter=query.get_filter_query(),
        sort=list(query.spec.cut.sort),
        projection=_query_projection(query),
        skip=query.spec.cut.skip,
        limit=query.spec.cut.limit,
        options=dict(query.pymongo_kwargs),
    )


def rows_stages(query: "FindMany[Any]") -> list[dict[str, Any]]:
    """The pipeline of the rows read of `query`: the pipeline that the query
    builds and the projection of the result model. A plain query sends no
    pipeline, this is the one that gives the same rows."""
    stages = query.build_aggregation_pipeline()
    projection = _query_projection(query)
    if projection is not None:
        stages.append({"$project": projection})
    return stages


EXPLAIN_VERBOSITY = get_args(ExplainVerbosity)


def explained_options(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The options of the query that an explained command repeats, written
    for a command document: the plan must be the one of the real run."""
    options = for_command(of_pipeline(arguments))
    collation = options.get("collation")
    if isinstance(collation, Collation):
        options["collation"] = collation.document
    return options


# the options of a `find` of the driver, by the name that the server's find
# command has (the others, such as `comment`, `let`, `min`, `max`, `hint`,
# `collation`, are written the same)
_FIND_COMMAND_NAMES = {
    "max_time_ms": "maxTimeMS",
    "batch_size": "batchSize",
    "allow_disk_use": "allowDiskUse",
    "no_cursor_timeout": "noCursorTimeout",
    "allow_partial_results": "allowPartialResults",
    "return_key": "returnKey",
    "show_record_id": "showRecordId",
    "max_scan": "maxScan",
}


def _explained_find_options(options: Mapping[str, Any]) -> dict[str, Any]:
    made: dict[str, Any] = {}
    for name, value in options.items():
        if name == "cursor_type":
            # the driver's cursor types, as the flags of the command
            if value in (CursorType.TAILABLE, CursorType.TAILABLE_AWAIT):
                made["tailable"] = True
            if value == CursorType.TAILABLE_AWAIT:
                made["awaitData"] = True
        elif name == "oplog_replay":
            # a flag of the command: the driver leaves it out when it is off
            if value:
                made["oplogReplay"] = True
        elif name == "hint" and isinstance(value, list | tuple):
            made["hint"] = dict(value)
        elif isinstance(value, Collation):
            made[name] = value.document
        else:
            made[_FIND_COMMAND_NAMES.get(name, name)] = value
    return made


def _explained_aggregate_options(
    options: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The options of the aggregate that an explain repeats, and its cursor
    document (the batch size is the cursor's)."""
    made = dict(options)
    cursor: dict[str, Any] = {}
    if "batchSize" in made:
        cursor["batchSize"] = made.pop("batchSize")
    collation = made.get("collation")
    if isinstance(collation, Collation):
        made["collation"] = collation.document
    return made, cursor


def check_verbosity(verbosity: str) -> None:
    """Refuse a verbosity that the server's explain does not know."""
    if verbosity not in EXPLAIN_VERBOSITY:
        raise QueryError(
            f"verbosity is one of {', '.join(EXPLAIN_VERBOSITY)}, got "
            f"{verbosity!r}",
            hint=f"Use one of: {', '.join(EXPLAIN_VERBOSITY)}.",
        )


def explain_document(
    command: RowsPlan, collection_name: str, verbosity: str
) -> dict[str, Any]:
    """The server command that explains the rows `command`: its own `find` or
    `aggregate`, with the options of the command, so that the plan is the one
    of the real run."""
    explained: dict[str, Any]
    if isinstance(command, AggregateCommand):
        options, cursor = _explained_aggregate_options(command.options)
        explained = {
            "aggregate": collection_name,
            "pipeline": command.stages,
            "cursor": cursor,
            **options,
        }
    else:
        explained = {"find": collection_name, "filter": command.filter}
        if command.sort:
            explained["sort"] = dict(command.sort)
        if command.projection is not None:
            explained["projection"] = command.projection
        if command.skip:
            explained["skip"] = command.skip
        if command.limit:
            explained["limit"] = command.limit
        explained.update(_explained_find_options(command.options))
    return {"explain": explained, "verbosity": verbosity}


def _plan_count(query: Any) -> CountPlan:
    """The one shape of a count: a query that reads links or has a search stage
    selects with its pipeline and `$count`; any other query uses `count_documents`
    with its filter, skip, and limit (the order does not change a number, so no sort)."""
    options = for_read_command(query.pymongo_kwargs, aggregate=False)
    if query._uses_pipeline:
        stages = query.build_aggregation_pipeline()
        return AggregateCommand(
            stages=[
                *(stage for stage in stages if "$sort" not in stage),
                {"$count": "count"},
            ],
            options=options,
        )
    if query.spec.cut.skip > 0:
        options["skip"] = query.spec.cut.skip
    if query.spec.cut.limit > 0:
        options["limit"] = query.spec.cut.limit
    return CountCommand(filter=query.get_filter_query(), options=options)


def _plan_exists(query: Any) -> ExistsPlan:
    if query._uses_pipeline:
        return AggregateCommand(
            stages=[
                *query.build_aggregation_pipeline(),
                {"$limit": 1},
                {"$project": {"_id": 1}},
            ],
            options=for_read_command(query.pymongo_kwargs, aggregate=True),
        )
    skip = query.spec.cut.skip
    options = dict(query.pymongo_kwargs)
    if skip > 0:
        options["skip"] = skip
    return ExistsCommand(filter=query.get_filter_query(), options=options)


def _plan_one(query: Any) -> OneCommand:
    options = dict(query.pymongo_kwargs)
    if query.spec.cut.skip > 0:
        options["skip"] = query.spec.cut.skip
    if query.spec.cut.sort:
        options["sort"] = list(query.spec.cut.sort)
    return OneCommand(
        filter=query.get_filter_query(),
        projection=_query_projection(query),
        options=options,
    )


async def run_one(
    command: OneCommand,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> Any:
    """Send the one `command` to `collection` and give the document that the
    driver gives, or None."""
    with wrapping_unknown_options("find_one()", command.options):
        return await collection.find_one(
            command.filter,
            command.projection,
            session=session,
            **command.options,
        )


def is_unreadable_key(key: str) -> bool:
    """The server refuses a key with an empty part or a part that starts with
    `$`; such a key is not read through a pipeline."""
    return any(part == "" or part.startswith("$") for part in key.split("."))


def _plan_distinct(
    query: Any, key: str, driver_options: Mapping[str, Any]
) -> DistinctPlan:
    options = for_read_command(
        {**query.pymongo_kwargs, **driver_options}, aggregate=False
    )
    if not query._uses_pipeline:
        return DistinctCommand(
            key=key, filter=query.get_filter_query(), options=options
        )
    if is_unreadable_key(key):
        return DistinctCommand(
            key=key, filter={"_id": {"$exists": False}}, options=options
        )
    unordered = query._with_spec(
        query.spec.replace(cut=query.spec.cut.unordered())
    )
    return AggregateCommand(
        stages=[
            *unordered.build_aggregation_pipeline(),
            *query._distinct_stages(key),
        ],
        options=options,
    )


async def run_distinct(
    command: DistinctPlan,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> list[Any]:
    """Send the distinct `command` to `collection` and give the values."""
    if isinstance(command, DistinctCommand):
        with wrapping_unknown_options("distinct()", command.options):
            return await collection.distinct(
                command.key,
                command.filter,
                session=session,
                **command.options,
            )
    cursor = await run(command, collection, session)
    return [row["_id"] for row in await cursor.to_list()]


async def run_exists(
    command: ExistsPlan,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> bool:
    """Send the exists `command` to `collection` and give the answer."""
    if isinstance(command, ExistsCommand):
        with wrapping_unknown_options("exists()", command.options):
            found = await collection.find_one(
                command.filter,
                {"_id": 1},
                session=session,
                **command.options,
            )
        return found is not None
    cursor = await run(command, collection, session)
    return bool(await cursor.to_list(length=1))


async def run_count(
    command: CountPlan,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> int:
    """Send the count `command` to `collection` and give the number."""
    if isinstance(command, CountCommand):
        with wrapping_unknown_options("count()", command.options):
            return await collection.count_documents(
                command.filter,
                session=session,
                **command.options,
            )
    cursor = await run(command, collection, session)
    results = await cursor.to_list()
    return results[0]["count"] if results else 0


@overload
async def execute_read(
    query: "FindQuery[Any]",
    shape: Literal["count"],
    *,
    session: "AsyncClientSession | None" = None,
) -> int: ...
@overload
async def execute_read(
    query: "FindQuery[Any]",
    shape: Literal["exists"],
    *,
    session: "AsyncClientSession | None" = None,
) -> bool: ...
@overload
async def execute_read(
    query: "FindOne[Any]",
    shape: Literal["one"],
    *,
    session: "AsyncClientSession | None" = None,
) -> Any: ...
@overload
async def execute_read(
    query: "FindMany[Any]",
    shape: Literal["rows"],
    *,
    session: "AsyncClientSession | None" = None,
) -> "AsyncCommandCursor[dict[str, Any]] | AsyncCursor[dict[str, Any]]": ...
@overload
async def execute_read(
    query: "FindMany[Any]",
    shape: Literal["distinct"],
    *,
    key: str,
    driver_options: Mapping[str, Any] | None = None,
    session: "AsyncClientSession | None" = None,
) -> list[Any]: ...
async def execute_read(
    query: Any,
    shape: Literal["one", "count", "exists", "distinct", "rows"],
    *,
    key: str | None = None,
    driver_options: Mapping[str, Any] | None = None,
    session: "AsyncClientSession | None" = None,
) -> Any:
    """The one place that reads a row, a number, an answer or the different
    values for a query. In this order: the text of the query is embedded when
    the read goes through the pipeline, the command is planned, and it is sent
    to the collection of the query in `session` (the session of the query when
    none is given). A distinct of a key that no document can have needs no
    text."""
    ready = await query._for_read(
        embed=shape != "distinct" or not is_unreadable_key(str(key))
    )
    session = session if session is not None else ready.session
    collection = ready._collection()
    if shape == "one":
        # A model with a native decoder is read as raw bytes and decoded at
        # once; any other model is read as an ordinary document.
        decoder = ready._raw_decoder()
        found = await run_one(
            plan(ready, "one"),
            collection if decoder is None else raw_collection(collection),
            session,
        )
        return found if decoder is None or found is None else decoder(found)
    if shape == "rows":
        if ready._raw_decoder() is not None:
            collection = raw_collection(collection)
        return await run(plan(ready, "rows"), collection, session)
    if shape == "count":
        return await run_count(plan(ready, "count"), collection, session)
    if shape == "exists":
        return await run_exists(plan(ready, "exists"), collection, session)
    return await run_distinct(
        plan(ready, "distinct", key=str(key), driver_options=driver_options),
        collection,
        session,
    )


async def read_stored(
    query: "FindQuery[Any]", key: Any, names: Sequence[str]
) -> dict[str, Any] | None:
    """The stored values under `names` of the document with the id `key`, as
    the database holds them (no model, no cache), read from the collection of
    the query in its session. The caller has checked that the row is a row of
    the query; this is only the read by id."""
    return await query._collection().find_one(
        {"_id": key},
        projection={name: 1 for name in names},
        session=query.session,
    )


async def run(
    command: RowsPlan | AggregateCommand,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> "AsyncCommandCursor[dict[str, Any]] | AsyncCursor[dict[str, Any]]":
    """Send `command` to `collection` and give the open cursor."""
    if isinstance(command, AggregateCommand):
        return await run_aggregate(command, collection, session)
    return run_find(command, collection, session)

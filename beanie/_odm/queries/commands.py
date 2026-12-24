"""The two commands that reach the driver as a cursor, and the only calls of
`aggregate` and `find` of the query layer. A query builds a command value
(`find/plan.py` for a find, an aggregation and the id read of a linked write
on their own) and sends it here; the driver options are wrapped in this one
place."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pymongo.errors import OperationFailure

from beanie._odm.queries.pivot import pivot_checks
from beanie._odm.queries.source import TextSearch, VectorSearch
from beanie._odm.rank_fusion import RankFusion
from beanie._odm.utils.driver_options import wrapping_unknown_options
from beanie.exceptions import SearchNotSupportedError

if TYPE_CHECKING:
    from pymongo.asynchronous.client_session import AsyncClientSession
    from pymongo.asynchronous.collection import AsyncCollection
    from pymongo.asynchronous.command_cursor import AsyncCommandCursor
    from pymongo.asynchronous.cursor import AsyncCursor


ExplainVerbosity = Literal[
    "queryPlanner", "executionStats", "allPlansExecution"
]


@dataclass(frozen=True)
class FindCommand:
    """A `find` of the server: the rows of a query that reads no link and has
    no search stage."""

    filter: dict[str, Any]
    sort: list[tuple[str, Any]]
    projection: dict[str, Any] | None
    skip: int
    limit: int
    options: dict[str, Any]


@dataclass(frozen=True)
class AggregateCommand:
    """An `aggregate` of the server: the pipeline of a query that reads links
    or has a search stage, and the driver options."""

    stages: list[dict[str, Any]]
    options: dict[str, Any]


@dataclass(frozen=True)
class SearchStageNeed:
    """What a server must have to run a search stage, and the answers it gives
    when it has not: the `code` values of its `OperationFailure`. The stage is
    named in the error by the call that builds it."""

    stage: str
    codes: frozenset[int]
    call: str
    needs: str
    hint: str


# the server codes: 31082 (MongoDB 8.0+) and 6047401 (MongoDB 6.0/7.0) mean
# "$search and $vectorSearch need Atlas or an Atlas local deployment"; 224
# (MongoDB 8.0) and 40324 (MongoDB 6.0/7.0 unrecognized pipeline stage) mean
# a stage that the server version does not have (`$rankFusion` before 8.1, or
# `$vectorSearch` on 6.0 servers without it)
SEARCH_STAGE_NEEDS = (
    SearchStageNeed(
        "$search",
        frozenset({31082, 6047401}),
        TextSearch.call,
        "Atlas Search",
        "Use a MongoDB Atlas cluster or mongodb-atlas-local; a plain "
        "MongoDB server has no Atlas Search.",
    ),
    SearchStageNeed(
        "$vectorSearch",
        frozenset({31082, 6047401, 40324}),
        VectorSearch.call,
        "Atlas Search",
        "Use a MongoDB Atlas cluster or mongodb-atlas-local; a plain "
        "MongoDB server has no vector search.",
    ),
    SearchStageNeed(
        "$rankFusion",
        frozenset({224, 40324}),
        RankFusion.call,
        "MongoDB 8.1 or newer",
        "Use MongoDB 8.1 or newer (a MongoDB Atlas cluster or "
        "mongodb-atlas-local of that version) for rank_fusion().",
    ),
    SearchStageNeed(
        "$rankFusion",
        frozenset({31082, 6047401}),
        RankFusion.call,
        "Atlas Search for its searches",
        "Use a MongoDB Atlas cluster or mongodb-atlas-local; the searches "
        "of a rank_fusion() need Atlas Search.",
    ),
)


@contextmanager
def explaining_search_refusal(stages: Sequence[Any]) -> Iterator[None]:
    """Run a call whose pipeline is `stages`: when the server refuses a search
    stage of it because it lacks what the stage needs, the failure comes out
    as `SearchNotSupportedError` that says what the server lacks and what to
    use, with the error of the driver in `__cause__`. Any other failure
    passes untouched."""
    try:
        yield
    except OperationFailure as error:
        names = {name for stage in stages for name in stage}
        for need in SEARCH_STAGE_NEEDS:
            if need.stage in names and error.code in need.codes:
                raise SearchNotSupportedError(
                    f"{need.call} needs {need.needs}: this server refused "
                    f"the {need.stage} stage",
                    hint=need.hint,
                ) from error
        raise


async def _send_aggregate(
    command: AggregateCommand,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> "AsyncCommandCursor[dict[str, Any]]":
    with (
        explaining_search_refusal(command.stages),
        wrapping_unknown_options("aggregate()", command.options),
    ):
        return await collection.aggregate(
            command.stages, session=session, **command.options
        )


async def check_pivots(
    command: AggregateCommand,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> None:
    """
    Ask the server about every pivot in the stages of `command` before they
    run (`pivot.py`): one small aggregate for each pivot, on the same
    collection, in the same session and with the same time limit, which
    reads the rows once more and gives at most one row, the first clash.
    Rows written between this question and the read are not part of the
    answer: a clash that appears then merges the columns (the last wins).

    :raises MalformedQueryError: the values of `on` of a pivot give clashing
        columns
    """
    limit = command.options.get("maxTimeMS")
    options = {} if limit is None else {"maxTimeMS": limit}
    for check in pivot_checks(command.stages):
        target = (
            collection
            if check.collection is None
            else collection.database[check.collection]
        )
        question = AggregateCommand(
            stages=[dict(stage) for stage in check.stages], options=options
        )
        cursor = await _send_aggregate(question, target, session)
        if await cursor.to_list(1):
            raise check.error()


async def run_aggregate(
    command: AggregateCommand,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> "AsyncCommandCursor[dict[str, Any]]":
    """Send an `aggregate` to `collection` and give the open cursor. The one
    call of `aggregate` of the query layer; a pivot in its stages is checked
    first (`check_pivots`), so every reader of a pipeline that comes through
    here, a Frame, a saved query or the data service, is."""
    await check_pivots(command, collection, session)
    return await _send_aggregate(command, collection, session)


def run_find(
    command: FindCommand,
    collection: "AsyncCollection[Any]",
    session: "AsyncClientSession | None",
) -> "AsyncCursor[dict[str, Any]]":
    """Send a `find` to `collection` and give the cursor. The one call of
    `find` of the query layer."""
    with wrapping_unknown_options("find()", command.options):
        return collection.find(
            filter=command.filter,
            sort=command.sort,
            projection=command.projection,
            skip=command.skip,
            limit=command.limit,
            session=session,
            **command.options,
        )

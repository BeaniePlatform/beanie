import asyncio
from abc import abstractmethod
from collections.abc import AsyncIterator, Generator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, TypeAlias, TypeVar, cast

from pydantic import BaseModel, ValidationError

from beanie._odm.database_context import adopt
from beanie._odm.enums import OnError
from beanie._odm.queries.cache_gate import CacheGate
from beanie._odm.queries.result import ReadResult, RowError
from beanie._odm.utils.driver_errors import DRIVER_ERRORS, reraise
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.parsing import parse_obj
from beanie._odm.utils.raw_decode import RawDecoder
from beanie.exceptions import QueryError, StateError, StoredDataError

if TYPE_CHECKING:
    from pymongo.asynchronous.command_cursor import AsyncCommandCursor
    from pymongo.asynchronous.cursor import AsyncCursor
    from pymongo.asynchronous.database import AsyncDatabase

CursorResultType = TypeVar("CursorResultType")

# What `get_cursor()` returns: an aggregation cursor, a find cursor, or None.
OpenCursor: TypeAlias = (
    "AsyncCommandCursor[dict[str, Any]] | AsyncCursor[dict[str, Any]] | None"
)

# to_list parses this many documents, then lets the event loop run other
# tasks before the next chunk. About 10 ms of work per chunk at 20 us per
# document: no visible change in throughput, much shorter stalls.
PARSE_CHUNK = 500


@dataclass(slots=True)
class QueryRun:
    """
    The state of one run of a query, which lives for one await. The query
    itself never changes: what a run learns on the way (the version of the
    cache read before the query ran, which `_set_cache` hands back) is kept
    here and goes away with the run.
    """

    cache_version: Any = None


class BaseCursorQuery(Generic[CursorResultType]):
    """
    BaseCursorQuery class. Wrapper over AsyncCursor,
    which parse result with model
    """

    if TYPE_CHECKING:
        # given by DatabaseQueryInterface, which every cursor query has

        def remembered_database(self) -> "AsyncDatabase | None": ...

        document_model: Any

    @abstractmethod
    def get_projection_model(self) -> type[BaseModel] | None: ...

    def _raw_decoder(self) -> "RawDecoder | None":
        """The decoder for a cursor of raw documents, or None when the cursor
        gives the dicts pymongo decodes (the default). A query class that
        reads raw documents returns one here and opens its cursor on
        `raw_collection(...)`."""
        return None

    def _on_error(self) -> OnError:
        """How stored rows that fail model validation are handled."""
        return OnError.STRICT

    @abstractmethod
    async def get_cursor(self) -> OpenCursor: ...

    def __aiter__(self) -> AsyncIterator[CursorResultType]:
        """Every `async for` over the query starts a new cursor. The query
        describes what to read and can be run many times; a loop that stops
        early leaves the next one untouched."""
        return self._rows()

    def __await__(self) -> Generator[Any, None, list[CursorResultType]]:
        """Run the query and return all results as a list, the same as
        `await query.to_list()`."""
        return self.to_list().__await__()

    async def _open(self) -> Any:
        """Open the cursor of the query. A driver error is given the place
        (model and database); a query that has no cursor is a bug."""
        try:
            cursor = await self.get_cursor()
        except DRIVER_ERRORS as error:
            reraise(
                with_place(
                    error,
                    model=self.document_model,
                    database=self.remembered_database(),
                )
            )
        if cursor is None:
            raise StateError(
                "the cursor is not open",
                hint="This is a bug in Beanie: report it.",
            )
        return cursor

    async def _rows(self) -> AsyncIterator[CursorResultType]:
        if self._on_error() is OnError.COLLECT:
            raise QueryError(
                "async for cannot be used with on_error=OnError.COLLECT: "
                "COLLECT returns a ReadResult(documents, errors) rather than "
                "yielding individual documents.",
                hint="Use await query.to_list() or await query to receive a "
                "ReadResult(documents, errors).",
            )
        cursor: Any = None
        try:
            cursor = await self._open()
            # asked once with the cursor, not once per document
            decoder = self._raw_decoder()
            projection = self.get_projection_model()
            database = self.remembered_database()
            while True:
                try:
                    next_item = await cursor.__anext__()
                except StopAsyncIteration:
                    return
                except DRIVER_ERRORS as error:
                    reraise(
                        with_place(
                            error,
                            model=self.document_model,
                            database=self.remembered_database(),
                        )
                    )
                if decoder is not None:
                    next_item = decoder(next_item)
                if projection is None:
                    # No projection model configured means the caller wants
                    # the raw pymongo document back - CursorResultType is
                    # dict[str, Any] in that case, by the caller's own choice.
                    yield cast(CursorResultType, next_item)
                    continue
                parsed_item = parse_obj(projection, next_item)
                adopt(parsed_item, database)
                yield cast(CursorResultType, parsed_item)
        finally:
            if cursor is not None:
                await cursor.close()

    @property
    @abstractmethod
    def _cache_gate(self) -> CacheGate:
        """The gate to the cache of the query."""

    async def _get_cache(self, run: QueryRun) -> list[dict[str, Any]] | None:
        """The cached rows of the query, or None; the version that was read
        is kept in `run`."""
        read = await self._cache_gate.get()
        if read is None:
            return None
        run.cache_version = read.version
        return read.value

    async def _set_cache(
        self, data: list[dict[str, Any]], run: QueryRun
    ) -> None:
        """Cache the rows, with the version that `_get_cache` kept in
        `run`."""
        await self._cache_gate.set(data, run.cache_version)

    async def to_list(
        self, length: int | None = None
    ) -> list[CursorResultType]:
        """
        Get list of documents

        :param length: Optional[int] - length of the list
        :return: Union[List[BaseModel], List[Dict[str, Any]]]

        :raises QueryError: `length` is 0 or negative
        """
        # The cache is read before the cursor is asked for. Getting the cursor
        # of an aggregation or a fetch_links query runs it on the server, and
        # of a text vector search it first embeds the text, so a hit must not
        # do either.
        # A list cut to `length` is not the result the cache key stands for, so
        # a call with a length neither reads nor writes the cache.
        if length is not None and not (
            isinstance(length, int) and length >= 1
        ):
            raise QueryError(
                f"to_list({length}) needs a length of 1 or more, or none "
                "for the whole result.",
                hint="Example: await query.to_list(10), or "
                "await query.limit(10).to_list().",
            )
        use_cache = length is None
        run = QueryRun()
        pymongo_list = await self._get_cache(run) if use_cache else None

        if pymongo_list is None:
            cursor: Any = None
            try:
                cursor = await self._open()
                pymongo_list = await cursor.to_list(length)
            except DRIVER_ERRORS as error:
                reraise(
                    with_place(
                        error,
                        model=self.document_model,
                        database=self.remembered_database(),
                    )
                )
            finally:
                if cursor is not None:
                    await cursor.close()
            if use_cache:
                await self._set_cache(pymongo_list, run)
        projection = self.get_projection_model()
        decoder = self._raw_decoder()
        if projection is not None:
            collect = self._on_error() is OnError.COLLECT
            parsed: list[Any] = []
            errors: list[RowError] = []
            model_name = self.document_model.__name__
            for start in range(0, len(pymongo_list), PARSE_CHUNK):
                if start:
                    await asyncio.sleep(0)
                chunk = pymongo_list[start : start + PARSE_CHUNK]
                if decoder is not None:
                    chunk = [decoder(i) for i in chunk]
                if not collect:
                    parsed.extend(parse_obj(projection, i) for i in chunk)
                else:
                    for item in chunk:
                        try:
                            parsed.append(parse_obj(projection, item))
                        except StoredDataError as exc:
                            cause = exc.__cause__
                            if not isinstance(cause, ValidationError):
                                raise
                            row_id = item.get("_id")
                            errors.append(
                                RowError(
                                    id=row_id,
                                    error=cause,
                                    hint=(
                                        f"Inspect raw data with {model_name}."
                                        f"find({{'_id': {row_id!r}}}).raw()."
                                    ),
                                )
                            )
            adopt(parsed, self.remembered_database())
            if collect:
                return cast(
                    Any,
                    ReadResult(documents=parsed, errors=errors),
                )
            return cast(list[CursorResultType], parsed)
        return cast(list[CursorResultType], pymongo_list)

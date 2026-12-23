"""The query that `FindOne.replace_one()` builds. It holds the call and sends
nothing; `await` runs the replace and gives a WriterResult (`raw` is the
pymongo UpdateResult), or None when the operation was queued on a bulk
writer."""

from collections.abc import Generator, Mapping
from typing import TYPE_CHECKING, Any

from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.results import UpdateResult

from beanie._odm.bulk import BulkWriter, WriterResult
from beanie._odm.queries.capabilities import refuse_write
from beanie._odm.queries.unawaited import WatchedQuery
from beanie._odm.utils.query_checks import refuse_query_bool

if TYPE_CHECKING:
    from beanie._odm.queries.find.one import FindOne
    from beanie.documents import Document


class ReplaceOne(WatchedQuery):
    """
    A lazy replace of the first found document by another one. Build it with
    `Model.find_one(...).replace_one(document)` and `await` it:

        result = await Product.find_one(Product.sku == "a").replace_one(new)

    Nothing is sent before the await. A query that is built and freed
    without an await gives one RuntimeWarning.
    """

    def __bool__(self) -> bool:
        raise refuse_query_bool(self)

    def __init__(
        self,
        source: "FindOne[Any]",
        document: "Document",
        *,
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        pymongo_kwargs: Mapping[str, Any],
    ) -> None:
        refuse_write(source.document_model, "replace")
        self._source = source
        self._document = document
        self._session = session
        self._bulk_writer = bulk_writer
        self._pymongo_kwargs = dict(pymongo_kwargs)
        self._start_watch()

    def __await__(self) -> Generator[Any, None, WriterResult | None]:
        """
        Run the replace.

        :return: a `WriterResult` (`raw` is the pymongo UpdateResult), or None
            when a bulk writer queued it
        """
        self._mark_awaited()
        return self._run().__await__()

    async def _run(self) -> WriterResult | None:
        result = await self._source._run_replace_one(
            self._document,
            self._session,
            self._bulk_writer,
            self._pymongo_kwargs,
        )
        if isinstance(result, UpdateResult):
            return WriterResult.from_update(result)
        return None

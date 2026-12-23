from collections.abc import Generator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar

from pymongo import DeleteMany as DeleteManyPyMongo
from pymongo import DeleteOne as DeleteOnePyMongo
from pymongo import UpdateMany as UpdateManyPyMongo
from pymongo import UpdateOne as UpdateOnePyMongo
from pymongo.results import DeleteResult

from beanie._odm.bulk import BulkWriter, WriterResult
from beanie._odm.queries.capabilities import refuse_write
from beanie._odm.queries.database import DatabaseQueryInterface
from beanie._odm.queries.linked_write import Selection
from beanie._odm.queries.session import SessionQueryInterface
from beanie._odm.queries.spec import QuerySpec
from beanie._odm.queries.unawaited import UnawaitedWatch
from beanie._odm.utils.query_checks import refuse_query_bool

if TYPE_CHECKING:
    from beanie._odm.actions import AfterWrite
    from beanie.documents import Document


class DeleteQuery(
    UnawaitedWatch,
    SessionQueryInterface,
    DatabaseQueryInterface,
):
    """
    Deletion Query
    """

    def __bool__(self) -> bool:
        raise refuse_query_bool(self)

    def __init__(
        self,
        document_model: type["Document"],
        find_query: Mapping[str, Any],
        *,
        bulk_writer: BulkWriter | None = None,
        soft_delete_update: Mapping[str, Any] | None = None,
        **pymongo_kwargs: Any,
    ):
        refuse_write(document_model, "delete")
        self.document_model = document_model
        self.spec = QuerySpec(pymongo_kwargs=pymongo_kwargs)
        self._remember_database()
        self.find_query = find_query
        # set for a delete through a link criterion or with sort, skip or
        # limit: see linked_write
        self.selection: Selection | None = None
        # filters the ids must still pass (a soft delete never marks a row
        # that is already marked)
        self.keep_filters: Sequence[Mapping[str, Any]] = ()
        self.bulk_writer = bulk_writer
        # set by the write of a document (`_evolve`): the work that follows
        # the write, given to the writer with the operation
        self._after_write: AfterWrite | None = None
        # Set for a model with soft delete: the update that marks rows as
        # deleted instead of removing them.
        self.soft_delete_update = soft_delete_update
        self._start_watch()

    async def _write_filter(self, first_only: bool) -> Mapping[str, Any]:
        """The filter of the delete. With a selection (links, or sort, skip,
        limit) the ids are read first and the delete is by them;
        the query itself is not changed."""
        if self.selection is None:
            return self.find_query
        ids = await self.selection.ids(self.session, first_only=first_only)
        return self.selection.write_filter(
            self.find_query, ids, self.keep_filters
        )

    def _write_kwargs(self) -> dict[str, Any]:
        """The driver arguments of the delete: the collation of the selection
        (the filter is repeated with it) and the ones of the delete call."""
        selected = (
            {} if self.selection is None else self.selection.write_kwargs()
        )
        return {**selected, **self.pymongo_kwargs}

    def _marking_update(self) -> Mapping[str, Any] | None:
        """The update that marks rows deleted, with the new revision for a
        model that has one; None for a hard
        delete."""
        update = self.soft_delete_update
        if update is None:
            return None
        return self._gateway.revised(update)

    def _bulk_operation(
        self, many: bool, find_query: Mapping[str, Any]
    ) -> (
        DeleteManyPyMongo
        | DeleteOnePyMongo
        | UpdateManyPyMongo
        | UpdateOnePyMongo
    ):
        update = self._marking_update()
        if update is not None:
            return self._gateway.update_operation(
                find_query,
                update,
                many=many,
                call="delete()",
                options=self.pymongo_kwargs,
                **self.pymongo_kwargs,
            )
        return self._gateway.delete_operation(
            find_query,
            many=many,
            call="delete()",
            options=self.pymongo_kwargs,
            **self.pymongo_kwargs,
        )

    async def _mark_deleted(
        self,
        update: Mapping[str, Any],
        many: bool,
        find_query: Mapping[str, Any],
    ) -> DeleteResult:
        """Run the soft delete update. The result has the shape of a delete
        result: `deleted_count` is the number of rows marked."""
        result = await self._gateway.update(
            find_query,
            update,
            many=many,
            session=self.session,
            call="delete()",
            options=self.pymongo_kwargs,
            **self._write_kwargs(),
        )
        if not result.acknowledged:
            # w=0: the driver has no count to give
            return DeleteResult({"ok": 1.0}, acknowledged=False)
        return DeleteResult(
            {"n": result.matched_count, "ok": 1.0}, acknowledged=True
        )

    # whether the delete reaches every row that matches (DeleteMany) or the
    # first one only (DeleteOne)
    _many: ClassVar[bool]

    def __await__(
        self,
    ) -> Generator[Any, None, WriterResult | None]:
        """
        Run the delete: the rows that match are removed (the first row only
        for `DeleteOne`), or the removal is queued when a bulk writer is set.

        :return: a `WriterResult`, or None when it was queued
        """
        self._mark_awaited()
        many = self._many
        find_query = yield from self._write_filter(
            first_only=not many
        ).__await__()
        if self.bulk_writer is not None:
            self.bulk_writer._add_operation(
                self.document_model,
                self._bulk_operation(many, find_query),
                session=self.session,
                database=self._database,
                after=self._after_write,
                call="delete()",
                options=self.pymongo_kwargs,
            )
            return None
        update = self._marking_update()
        if update is not None:
            marked = yield from self._mark_deleted(
                update, many, find_query
            ).__await__()
            return WriterResult.from_delete(marked)
        deleted = yield from self._gateway.delete(
            find_query,
            many=many,
            session=self.session,
            call="delete()",
            options=self.pymongo_kwargs,
            **self._write_kwargs(),
        ).__await__()
        return WriterResult.from_delete(deleted)


class DeleteMany(DeleteQuery):
    _many = True


class DeleteOne(DeleteQuery):
    _many = False

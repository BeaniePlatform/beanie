from collections.abc import Coroutine, Generator, Mapping
from typing import (
    TYPE_CHECKING,
    Any,
    Unpack,
    cast,
    overload,
)

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.results import UpdateResult

from beanie._odm.actions import AfterWrite
from beanie._odm.bulk import BulkWriter
from beanie._odm.database_context import adopt
from beanie._odm.fields.stored_file import untouched_file_fields
from beanie._odm.queries.cache_gate import read_cache_key
from beanie._odm.queries.delete import DeleteOne
from beanie._odm.queries.find.base import (
    FindQuery,
    FindQueryProjectionType,
    FindQueryResultType,
)
from beanie._odm.queries.find.plan import execute_read
from beanie._odm.queries.find_options import (
    QUERY_LEVEL,
    FindOneOptions,
    apply_options,
)
from beanie._odm.queries.linked_write import (
    refuse_bulk_writer,
)
from beanie._odm.queries.replace import ReplaceOne
from beanie._odm.queries.scope import scoped_stored_names
from beanie._odm.queries.sort_keys import read_keys
from beanie._odm.queries.update import UpdateOne, UpdateResponse
from beanie._odm.revision import RevisionChange
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.encoder import Encoder
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.parsing import parse_obj
from beanie._odm.utils.query_checks import (
    check_count,
    check_projection_model,
)
from beanie.exceptions import DocumentNotFoundError, QueryError

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany
    from beanie.documents import Document


class FindOne(FindQuery[FindQueryResultType]):
    """
    Find One query class
    """

    UpdateQueryType = UpdateOne
    DeleteQueryType = DeleteOne

    def __init__(
        self,
        document_model: type["Document"],
        many_query_class: "type[FindMany[Any]] | None" = None,
    ):
        """
        :param document_model: the model the query reads
        :param many_query_class: the class of the many query that reads for
            this one; the model gives its own, so
            that the query asks nothing of the model. None is `FindMany`.
        """
        super().__init__(document_model)
        self._many_query_class = many_query_class

    @overload
    def project(
        self: "FindOne[FindQueryResultType]",
        projection_model: None = None,
    ) -> "FindOne[FindQueryResultType]": ...

    @overload
    def project(
        self: "FindOne[FindQueryResultType]",
        projection_model: type[FindQueryProjectionType],
    ) -> "FindOne[FindQueryProjectionType]": ...

    def project(
        self: "FindOne[FindQueryResultType]",
        projection_model: type[FindQueryProjectionType] | None = None,
    ) -> "FindOne[FindQueryResultType] | FindOne[FindQueryProjectionType]":
        """
        Shape the result of this query into `projection_model` (or reset to
        the document model when `None`), returning a new `FindOne`.
        """
        return cast(
            "FindOne[FindQueryResultType] | FindOne[FindQueryProjectionType]",
            super().project(projection_model),
        )

    def raw(
        self, projection: Mapping[str, Any] | None = None
    ) -> "FindOne[dict[str, Any]]":
        """
        Return the matching row as a raw PyMongo dict (or `None`) without
        Pydantic parsing or Beanie decoding.

        :param projection: an optional MongoDB projection dict (such as
            `{"name": 1}`), or `None` for the full stored document
        :return: a new `FindOne[dict[str, Any]]`; this one stays as it is
        :raises QueryError: when `projection` is not a `Mapping` with `str`
            keys or `None`
        """
        return cast("FindOne[dict[str, Any]]", super().raw(projection))

    @overload
    def find_one(
        self: "FindOne[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: None = None,
        **options: Unpack[FindOneOptions],
    ) -> "FindOne[FindQueryResultType]": ...

    @overload
    def find_one(
        self: "FindOne[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: type[FindQueryProjectionType],
        **options: Unpack[FindOneOptions],
    ) -> "FindOne[FindQueryProjectionType]": ...

    def find_one(
        self: "FindOne[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: type[FindQueryProjectionType] | None = None,
        **options: Unpack[FindOneOptions],
    ) -> "FindOne[FindQueryResultType] | FindOne[FindQueryProjectionType]":
        """
        Return a new `FindOne` refined with additional conditions and options.
        """
        query: FindOne[Any] = self._with_spec(
            self.spec.with_filter(conditions)
        )
        check_projection_model("projection_model=", projection_model)
        if projection_model is not None:
            query = query.project(projection_model)
        query = query._keep_session(session=options.get("session"))
        if options.get("on_error") is not None:
            raise QueryError(
                "find_one() does not take on_error: it reads a single row.",
                hint="Use find(..., on_error=OnError.COLLECT) for multiple documents, or find_one(...).raw() to read raw data.",
            )
        remaining = {k: v for k, v in options.items() if k not in QUERY_LEVEL}
        query = query._with_spec(apply_options(query.spec, remaining))
        if options.get("limit") is not None:
            raise QueryError(
                "find_one() does not take limit: it reads a single row.",
                hint="Leave limit out of find_one(), or use find(..., limit=...) to read multiple documents.",
            )
        skip = options.get("skip")
        if skip is not None:
            check_count("skip", skip)
            query = query._with_spec(
                query.spec.replace(cut=query.spec.cut.with_skip(skip or 0))
            )
        sort = options.get("sort")
        if sort is not None:
            keys = read_keys(
                [sort],
                stored_names=scoped_stored_names(
                    query.document_model, query.spec.scope
                ),
            )
            from beanie._encryption._rows import refuse_queryable_sort

            refuse_queryable_sort(query.document_model, keys)
            query = query._with_spec(query.spec.sorted_by(keys, False))
        return cast(
            "FindOne[FindQueryResultType] | FindOne[FindQueryProjectionType]",
            query,
        )

    def update(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        response_type: UpdateResponse | None = None,
        **pymongo_kwargs: Any,
    ) -> UpdateOne:
        """
        Build a pending `UpdateOne` query for the first matching document.
        """
        self._refuse_write_options("update", pymongo_kwargs)
        source = self._keep_session(session=session)
        target = cast(
            UpdateOne,
            self.UpdateQueryType(
                document_model=source.document_model,
                find_query=source.get_filter_query(for_write=True),
            ),
        )
        target = source._link_the_write(target, bulk_writer)
        target = source._hand_to_write(target)
        if self._after_write is not None:
            target = target._evolve(_after_write=self._after_write)
        target._mark_awaited()
        return target.update(
            *args,
            session=source.session,
            bulk_writer=bulk_writer,
            response_type=response_type,
            **pymongo_kwargs,
        )

    def _many_query(self) -> Any:
        # a new many query of the model, made here and not by the model: the
        # caller gives it the scope and the database of this query
        many_class = self._many_query_class
        if many_class is None:
            from beanie._odm.queries.find.many import FindMany

            many_class = FindMany
        return many_class(document_model=self.document_model)

    def _as_many(
        self, *, fetch_links: bool = False, **options: Any
    ) -> "FindMany[Any]":
        """The many query that reads for this one: it has the conditions, the
        database, the scope, the session and the driver arguments of this
        query (sort, skip and limit become the order of the read). With
        `fetch_links=True` it fetches the links, because the conditions may
        reach the linked documents; `options` are the other arguments
        of that read."""
        if fetch_links:
            options = {
                "fetch_links": True,
                "nesting_depth": self.spec.nesting_depth,
                "nesting_depths_per_field": self.spec.nesting_depths_per_field,
                **options,
            }
        many = self._scoped_like_this(
            self._hand_database_to(
                self._many_query().find_many(
                    *self.spec.filter,
                    session=self.session,
                    **options,
                    **self.pymongo_kwargs,
                )
            )
        )
        return many._with_spec(many.spec.replace(cut=self.spec.cut))

    def _link_the_write(
        self, target: Any, bulk_writer: BulkWriter | None = None
    ) -> Any:
        """A criterion on a linked document's field: the write runs in two
        steps, the ids of the first match and then the write by id.
        The write that goes on, a new one when it has a selection."""
        selection = self._selection()
        if selection is None:
            return target
        target._mark_awaited()  # refused below: not a dropped query
        refuse_bulk_writer(bulk_writer)
        return target._evolve(selection=selection)

    def restore(
        self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ) -> UpdateOne:
        """
        Undo the soft deletion of one document by emptying its deleted mark.

        It works like `restore` of a many-query, for the first document found.
        Build the query with `with_deleted=True`, so that it can see the removed
        rows.

            await Note.find_one(Note.title == "Draft", with_deleted=True).restore()

        :param session: the client session to run the update in
        :param bulk_writer: hand the operation to a BulkWriter, which will
            run it later
        :param pymongo_kwargs: extra keyword arguments for the pymongo update
        :return: the pending update (a chainable query object)
        """
        narrowed, restoring = self._restore_update()
        return narrowed.update(
            restoring,
            session=session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )

    def upsert(
        self,
        *args: Mapping[str, Any],
        on_insert: "Document",
        session: AsyncClientSession | None = None,
        response_type: UpdateResponse | None = None,
        **pymongo_kwargs: Any,
    ) -> UpdateOne:
        """
        Build a pending `UpdateOne` upsert query with `on_insert` fallback.
        """
        self._refuse_write_options("upsert", pymongo_kwargs)
        source = self._keep_session(session=session)
        target = cast(
            UpdateOne,
            self.UpdateQueryType(
                document_model=source.document_model,
                find_query=source.get_filter_query(for_write=True),
            ),
        )
        target = source._link_the_write(target)
        target = source._hand_to_write(target)
        return target.upsert(
            *args,
            on_insert=on_insert,
            response_type=response_type,
            **pymongo_kwargs,
        ).set_session(session=source.session)

    def update_one(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        response_type: UpdateResponse | None = None,
        **pymongo_kwargs: Any,
    ) -> UpdateOne:
        """
        Alias for `update()`.
        """
        return self.update(
            *args,
            session=session,
            bulk_writer=bulk_writer,
            response_type=response_type,
            **pymongo_kwargs,
        )

    def delete_one(
        self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        hard: bool = False,
        **pymongo_kwargs: Any,
    ) -> DeleteOne:
        """
        Turn the filter into a query that deletes one row.

        A model with soft deletion only flags the row as deleted; `hard`
        erases it physically.

        :param session: the client session to run the delete in
        :param bulk_writer: hand the operation to a BulkWriter, which will
            run it later
        :param hard: physically erase the row, for a model that otherwise
            only flags it
        :param pymongo_kwargs: extra keyword arguments for the pymongo delete
        :return: a DeleteOne query that runs when awaited
        """
        # delete() is typed as returning DeleteOne or DeleteMany. On a
        # one-query it is always DeleteOne, so say so to the type checker.
        return cast(
            DeleteOne,
            self.delete(
                session=session,
                bulk_writer=bulk_writer,
                hard=hard,
                **pymongo_kwargs,
            ),
        )

    def replace_one(
        self,
        document: "Document",
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ) -> ReplaceOne:
        """
        Build the replace of the found document by the provided one. The call
        sends nothing: `await` the result to run it, as with `update_one()`.

            await Product.find_one(Product.sku == "a").replace_one(new)

        :param document: Document - document, which will replace the found one
        :param session: Optional[AsyncClientSession] - pymongo session
        :param bulk_writer: Optional[BulkWriter] - Beanie bulk writer
        :param pymongo_kwargs: the arguments of the driver's replace:
            `upsert`, `collation`, `hint`, and, without a bulk writer,
            `bypass_document_validation`, `let` and `comment`. The
            `collation` and the `hint` of the query are taken too; the call
            wins. Any other argument is a `QueryError` with a hint
        :return: a ReplaceOne query; awaiting it gives a `WriterResult`
            (`raw` is the pymongo UpdateResult), or `None` when a bulk writer
            queued it
        :raises QueryError: (at the call) the query has an option that has
            no sense for a write (`max_time_ms`, ...), `document` is not an
            instance of this model, or `bulk_writer` is used with a selection
        :raises QueryError: (when awaited) a driver argument that a replace
            does not take
        """
        self._refuse_write_options("replace_one", pymongo_kwargs)
        self._check_replacement(document)
        source = self._keep_session(session=session)
        if source._selection() is not None:
            refuse_bulk_writer(bulk_writer)
        return ReplaceOne(
            source,
            document,
            session=source.session,
            bulk_writer=bulk_writer,
            pymongo_kwargs=pymongo_kwargs,
        )

    async def _run_replace_one(
        self,
        document: "Document",
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        pymongo_kwargs: Mapping[str, Any],
    ) -> UpdateResult | None:
        # what the query keeps for a write (its collation and hint), then
        # the arguments of the call, which win
        options = {**self.spec.write_options(), **pymongo_kwargs}
        change = RevisionChange.of([document])
        if change.revision is None:
            return await self._replace_one(
                document, session, bulk_writer, options, self._after_write
            )
        # every write changes the revision: the new one is in
        # the body that is written and, once the database has applied it, on
        # the object. A write that failed changed nothing, a queued one
        # changes the object when it is applied.
        change.apply()
        queued = bulk_writer is not None
        after = self._after_write
        if queued and after is None:
            # a plain `replace_one()` on a writer has no call of the ODM
            # around it: its after-work is made here
            after = AfterWrite(document, None, [])
        written = False
        try:
            result = await self._replace_one(
                document, session, bulk_writer, options, after
            )
            written = True
            if queued and after is not None:
                after.revision = change.revision
            return result
        finally:
            if queued or not written:
                change.restore()

    def _check_replacement(self, document: Any) -> None:
        """The replacement is a document of the model of this query.

        :raises QueryError: it is not
        """
        model = self.document_model
        if not isinstance(document, model):
            raise QueryError(
                f"replace_one takes a {model.__name__}, got "
                f"{type(document).__name__}",
                hint=f"Pass an instance of {model.__name__}; to change "
                "some fields of the first match use update().",
            )

    async def _replace_one(
        self,
        document: "Document",
        session: AsyncClientSession | None,
        bulk_writer: BulkWriter | None,
        options: dict[str, Any],
        after: AfterWrite | None,
    ) -> UpdateResult | None:
        source = self._keep_session(session=session)
        replacement = Encoder.dump(
            document,
            exclude={"_id"},
            keep_nulls=document.beanie_model.settings.keep_nulls,
        )
        selection = source._selection()
        if selection is not None:
            refuse_bulk_writer(bulk_writer)
            find_query = selection.write_filter(
                source.get_filter_query(for_write=True),
                await selection.ids(source.session, first_only=True),
            )
        else:
            find_query = source.get_filter_query(for_write=True)
        if bulk_writer is not None:
            bulk_writer._add_operation(
                source.document_model,
                source._gateway.replace_operation(
                    find_query,
                    replacement,
                    call="replace_one()",
                    options=options,
                ),
                session=source.session,
                database=source._database,
                after=after,
            )
            return None

        untouched_files = untouched_file_fields(document)
        if untouched_files:
            preserved = {
                key: {
                    "$cond": [
                        {
                            "$and": [
                                {"$ne": [{"$type": f"${key}"}, "missing"]},
                                {"$ne": [f"${key}.id", loaded_id]},
                            ]
                        },
                        f"${key}",
                        {"$literal": replacement.get(key)},
                    ]
                }
                for key, loaded_id in untouched_files
            }
            pipeline = [
                {
                    "$replaceWith": {
                        "$mergeObjects": [
                            {"$literal": replacement},
                            preserved,
                        ]
                    }
                }
            ]
            result = await source._gateway.update(
                find_query,
                pipeline,
                many=False,
                session=source.session,
                call="replace_one()",
                options=options,
                **options,
            )
        else:
            result = await source._gateway.replace(
                find_query,
                replacement,
                session=source.session,
                call="replace_one()",
                options=options,
            )
        if not result.acknowledged or result.upserted_id is not None:
            # an unacknowledged write (w=0) cannot say whether a row was
            # found: the caller asked not to know
            return result
        raw_result = result.raw_result
        if raw_result is None or not raw_result.get("updatedExisting"):
            raise with_place(
                DocumentNotFoundError(
                    f"replace_one matched no {self.document_model.__name__} "
                    "document",
                    hint="Check the filter of the query; to write a document "
                    "that may not be stored yet use save() or insert().",
                ),
                model=self.document_model,
            )
        return result

    async def _for_read(self, *, embed: bool = True) -> Any:
        """With `fetch_links` the conditions may reach the linked documents, so
        the many query reads for this one; else this query."""
        if self.spec.fetch_links:
            many = self._as_many(fetch_links=True)
            return await many._for_read(embed=embed)
        return self

    @wrap_driver_errors
    async def _find_one(self):
        """The raw document, or a parsed model when the links are fetched,
        or None."""
        if not self.spec.fetch_links:
            return await execute_read(self, "one")
        # Links are fetched by the many query. It has to see the documents
        # that this query sees: a marked document is read when the query
        # asks for it.
        many = self._as_many(
            fetch_links=True,
            projection_model=self.projection_model,
            ignore_cache=self.ignore_cache,
        )
        if self.spec.raw:
            many = many.raw(self.spec.raw_projection)
        return await many.first_or_none()

    @property
    def _cache_key(self) -> str:
        return read_cache_key(
            "FindOne",
            self.spec,
            filter_query=self.get_filter_query(),
            projection_model=self.projection_model,
        )

    def __await__(
        self,
    ) -> Generator[Coroutine, Any, FindQueryResultType | None]:
        """
        Run the query and read the first row that matches.

        :return: the document (or the projection model), or None when no row
            matches
        """
        # A query with a session does not use the cache: a transaction sees
        # its own uncommitted writes, and what it reads must not be shared.
        # A query with fetch_links is run (and cached) by the find_many it
        # hands over to, as raw documents that every backend can store, and
        # it gets ignore_cache from here.
        gate = self._cache_gate
        read = (
            None
            if self.spec.fetch_links
            else (yield from gate.get().__await__())
        )
        # Either the raw dict a cache hit stored, or whatever _find_one()
        # itself produces on a cache miss below (a dict, an already-parsed
        # model, or None).
        document: dict[str, Any] | BaseModel | None = (
            None if read is None else read.value
        )
        if document is None:
            document = yield from self._find_one().__await__()
            if read is not None:
                yield from gate.set(document, read.version).__await__()
        if document is None:
            return None
        if self.spec.raw:
            return cast(FindQueryResultType, document)
        result = document
        if type(document) is not self.projection_model:
            result = parse_obj(self.projection_model, document)
        adopt(result, self._database)
        return cast(FindQueryResultType, result)

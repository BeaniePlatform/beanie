from collections.abc import Mapping
from typing import (
    TYPE_CHECKING,
    Any,
    Self,
    TypeAlias,
    Unpack,
    cast,
    overload,
)

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.bulk import BulkWriter
from beanie._odm.enums import OnError
from beanie._odm.queries.aggregation import AggregationQuery
from beanie._odm.queries.aggregation_methods import AggregateQueryInterface
from beanie._odm.queries.cache_gate import read_cache_key
from beanie._odm.queries.cursor import BaseCursorQuery, OpenCursor
from beanie._odm.queries.delete import DeleteMany
from beanie._odm.queries.find.base import (
    FindQueryProjectionType,
    FindQueryResultType,
)
from beanie._odm.queries.find.distinct import DistinctMixin
from beanie._odm.queries.find.lookup_pipeline import LookupPipelineBuilder
from beanie._odm.queries.find.paginate import Page, paginate
from beanie._odm.queries.find.plan import (
    ExplainVerbosity,
    check_verbosity,
    execute_read,
    explain_document,
    plan,
    rows_stages,
)
from beanie._odm.queries.find.search import SearchMixin
from beanie._odm.queries.find_options import (
    QUERY_LEVEL,
    FindOptions,
    ScopedAggregateOptions,
    apply_options,
    take_scope,
)
from beanie._odm.queries.frame import Frame
from beanie._odm.queries.linked_write import refuse_bulk_writer
from beanie._odm.queries.links import links_of
from beanie._odm.queries.scope import scope_filter, scoped_stored_names
from beanie._odm.queries.sort_keys import SortKey, read_keys
from beanie._odm.queries.source import VectorSearch
from beanie._odm.queries.text_place import refuse_misplaced_text, split_text
from beanie._odm.queries.update import UpdateMany
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.driver_options import (
    of_pipeline,
    wrapping_unknown_options,
)
from beanie._odm.utils.query_checks import (
    check_count,
    check_pipeline,
    check_projection_model,
)
from beanie._pipeline import (
    DOCUMENT_SOURCE_STAGES,
    METADATA_SOURCE_STAGES,
    leading_stage_name,
)
from beanie.exceptions import (
    QueryError,
)

if TYPE_CHECKING:
    from beanie.documents import Document

# A stage of an aggregation pipeline.
Stage: TypeAlias = dict[str, Any]


class FindMany(
    SearchMixin[FindQueryResultType],
    DistinctMixin[FindQueryResultType],
    BaseCursorQuery[FindQueryResultType],
    AggregateQueryInterface,
):
    """
    A lazy query for many documents, built by `find` and `find_many`.

    Await it directly (`await query`), iterate over it with `async for`, or
    read it with `to_list()`. More calls can be chained on it before it is
    read.
    """

    UpdateQueryType = UpdateMany
    DeleteQueryType = DeleteMany

    @overload
    def find_many(
        self: "FindMany[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: None = None,
        **options: Unpack[FindOptions],
    ) -> "FindMany[FindQueryResultType]": ...

    @overload
    def find_many(
        self: "FindMany[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: type[FindQueryProjectionType],
        **options: Unpack[FindOptions],
    ) -> "FindMany[FindQueryProjectionType]": ...

    def find_many(
        self: "FindMany[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: type[FindQueryProjectionType] | None = None,
        **options: Unpack[FindOptions],
    ) -> "FindMany[FindQueryResultType] | FindMany[FindQueryProjectionType]":
        """
        Return a new `FindMany` refined with additional conditions and options.
        """
        if conditions and isinstance(self.spec.source, VectorSearch):
            raise QueryError(
                "Cannot add filter conditions after vector_search(): "
                "conditions after vector_search() would filter after the search limit instead of pre-filtering.",
                hint="Apply filter conditions before vector_search(), for example Model.find(cond).vector_search(...).",
            )
        query: FindMany[Any] = self._with_spec(
            self.spec.with_filter(conditions)
        )
        skip = options.get("skip")
        limit = options.get("limit")
        sort = options.get("sort")
        session = options.get("session")
        if skip is not None:
            query = query.skip(skip)
        if limit is not None:
            query = query.limit(limit)
        check_projection_model("projection_model=", projection_model)
        if projection_model is not None:
            query = query.project(projection_model)
        query = query._keep_session(session=session)
        # after `project`, which clears `raw` for `on_error`
        remaining = {k: v for k, v in options.items() if k not in QUERY_LEVEL}
        query = query._with_spec(apply_options(query.spec, remaining))
        # last: `with_children` decides which names `sort` can use
        if sort is not None:
            query = query.sort(sort)
        return cast(
            "FindMany[FindQueryResultType] | FindMany[FindQueryProjectionType]",
            query,
        )

    # The overloads below are repeated in FindOne on purpose: they only exist
    # for the type checker, which needs a return type that names the class.
    # The cache and key helpers live in FindQuery.

    @overload
    def project(
        self: "FindMany", projection_model: None
    ) -> "FindMany[FindQueryResultType]": ...

    @overload
    def project(
        self: "FindMany", projection_model: type[FindQueryProjectionType]
    ) -> "FindMany[FindQueryProjectionType]": ...

    def project(
        self: "FindMany",
        projection_model: type[FindQueryProjectionType] | None,
    ) -> "FindMany[FindQueryResultType] | FindMany[FindQueryProjectionType]":
        """
        Shape the results of this query into `projection_model` (or reset to
        the document model when `None`), returning a new `FindMany`.
        """
        return cast(
            "FindMany[FindQueryResultType] | FindMany[FindQueryProjectionType]",
            super().project(projection_model),
        )

    def raw(
        self, projection: Mapping[str, Any] | None = None
    ) -> "FindMany[dict[str, Any]]":
        """
        Return raw PyMongo dicts from the query without Pydantic parsing or
        Beanie decoding.

        :param projection: an optional MongoDB projection dict (such as
            `{"name": 1}`), or `None` for the full stored document
        :return: a new `FindMany[dict[str, Any]]`; this one stays as it is
        :raises QueryError: when `projection` is not a `Mapping` with `str`
            keys or `None`, or when combined with `on_error=OnError.COLLECT`
        """
        return cast("FindMany[dict[str, Any]]", super().raw(projection))

    @overload
    def find(
        self: "FindMany[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: None = None,
        **options: Unpack[FindOptions],
    ) -> "FindMany[FindQueryResultType]": ...

    @overload
    def find(
        self: "FindMany[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: type[FindQueryProjectionType],
        **options: Unpack[FindOptions],
    ) -> "FindMany[FindQueryProjectionType]": ...

    def find(
        self: "FindMany[FindQueryResultType]",
        *conditions: Mapping[Any, Any],
        projection_model: type[FindQueryProjectionType] | None = None,
        **options: Unpack[FindOptions],
    ) -> "FindMany[FindQueryResultType] | FindMany[FindQueryProjectionType]":
        """
        Alias for `find_many()`.
        """
        return self.find_many(
            *conditions, projection_model=projection_model, **options
        )

    def sort(
        self, *args: SortKey, merge: bool = False
    ) -> "FindMany[FindQueryResultType]":
        """
        Sort matching documents by `*args`, returning a new `FindMany`.
        """
        keys = read_keys(
            args,
            stored_names=scoped_stored_names(
                self.document_model, self.spec.scope
            ),
        )
        from beanie._encryption._rows import refuse_queryable_sort

        refuse_queryable_sort(self.document_model, keys)
        return self._with_spec(self.spec.sorted_by(keys, merge))

    def clear_sort(self) -> "FindMany[FindQueryResultType]":
        """
        Remove all the sort keys of the query.

        The skip, the limit and the filter stay as they are.

        :return: a new query; this one stays as it is
        """
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_sort(()))
        )

    def skip(self, n: int | None) -> "FindMany[FindQueryResultType]":
        """
        Pass over the first `n` rows of the result.

        `None` or 0 leaves the skip unset, whatever it was before.

        :param n: a whole number, 0 or more, or `None`
        :raises QueryError: when `n` is negative or not a whole number;
            the query is left as it was
        :return: a new query; this one stays as it is
        """
        check_count("skip", n)
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_skip(n or 0))
        )

    def clear_skip(self) -> "FindMany[FindQueryResultType]":
        """Remove the skip. The limit, the sort and the filter stay.

        :return: a new query; this one stays as it is
        """
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_skip(0))
        )

    def clear_limit(self) -> "FindMany[FindQueryResultType]":
        """Remove the limit. The skip, the sort and the filter stay.

        :return: a new query; this one stays as it is
        """
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_limit(0))
        )

    def limit(self, n: int | None) -> "FindMany[FindQueryResultType]":
        """
        Cap the number of rows of the result at `n`.

        `None` or 0 leaves the cap unset, whatever it was before.

        :param n: a whole number, 0 or more, or `None`
        :raises QueryError: when `n` is negative or not a whole number;
            the query is left as it was
        :return: a new query; this one stays as it is
        """
        check_count("limit", n)
        return self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_limit(n or 0))
        )

    def _options_of_a_derived_query(
        self,
        projection_model: type[BaseModel] | None,
        ignore_cache: bool | None,
        pymongo_kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        """The arguments that an aggregation or a frame made from this query
        takes from it, the one place that says so.

        - the projection model of the call wins; without one the projection
          of this query is the result model;
        - ignore_cache of the call wins, also a False over the True of this
          query; a call that names none (None) keeps the one of this query;
        - the keyword arguments of the call win over those of this query.
        """
        return {
            "projection_model": self._own_projection()
            if projection_model is None
            else projection_model,
            "ignore_cache": self.ignore_cache
            if ignore_cache is None
            else ignore_cache,
            **{**of_pipeline(self.pymongo_kwargs), **pymongo_kwargs},
        }

    def _as_many(self) -> "FindMany":
        # a query never changes, so the many query of a many query is this
        # very query
        return self

    def update(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ) -> UpdateMany:
        """
        Build a pending `UpdateMany` query for all matching documents.
        """
        self._refuse_write_options("update", pymongo_kwargs)
        source = self._keep_session(session=session)
        target = cast(
            UpdateMany,
            self.UpdateQueryType(
                document_model=source.document_model,
                find_query=source.get_filter_query(for_write=True),
            ),
        )
        selection = source._selection()
        if selection is not None:
            target._mark_awaited()
            refuse_bulk_writer(bulk_writer)
            target = target._evolve(selection=selection)
        target = source._hand_to_write(target)
        target._mark_awaited()
        return target.update(
            *args,
            session=source.session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )

    def restore(
        self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,  # extra driver options forwarded to update()
    ) -> UpdateMany:
        """
        Undo soft deletion on all matching soft-deleted documents.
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
        **pymongo_kwargs: Any,
    ) -> UpdateMany:
        """
        Build a pending `UpdateMany` upsert query with `on_insert` fallback.
        """
        self._refuse_write_options("upsert", pymongo_kwargs)
        source = self._keep_session(session=session)
        target = cast(
            UpdateMany,
            self.UpdateQueryType(
                document_model=source.document_model,
                find_query=source.get_filter_query(for_write=True),
            ),
        )
        selection = source._selection()
        if selection is not None:
            target = target._evolve(selection=selection)
        target = source._hand_to_write(target)
        return target.upsert(
            *args,
            on_insert=on_insert,
            **pymongo_kwargs,
        ).set_session(session=source.session)

    def update_many(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ) -> UpdateMany:
        """
        Alias for `update()`.
        """
        return self.update(
            *args,
            session=session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )

    def delete_many(
        self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        hard: bool = False,
        **pymongo_kwargs: Any,
    ) -> DeleteMany:
        """
        Alias for `delete()`.
        """
        return cast(
            DeleteMany,
            self.delete(
                session=session,
                bulk_writer=bulk_writer,
                hard=hard,
                **pymongo_kwargs,
            ),
        )

    def _split_scoped_aggregate_options(
        self,
        options: ScopedAggregateOptions,
    ) -> tuple["FindMany[FindQueryResultType]", bool | None, dict[str, Any]]:
        """Extract `session`, `ignore_cache`, and scope overrides from
        `ScopedAggregateOptions`, returning `(scoped_source, ignore_cache,
        driver_kwargs)`."""
        session = options.get("session")
        ignore_cache = options.get("ignore_cache")
        opts: dict[str, Any] = dict(options)
        opts.pop("session", None)
        opts.pop("ignore_cache", None)
        scoped, pymongo_kwargs = take_scope(self.spec, opts)
        source = self._with_spec(scoped)._keep_session(session=session)
        return source, ignore_cache, pymongo_kwargs

    @overload
    def aggregate(
        self,
        aggregation_pipeline: list[Any],
        projection_model: None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> AggregationQuery[dict[str, Any]]: ...

    @overload
    def aggregate(
        self,
        aggregation_pipeline: list[Any],
        projection_model: type[FindQueryProjectionType],
        **options: Unpack[ScopedAggregateOptions],
    ) -> AggregationQuery[FindQueryProjectionType]: ...

    def aggregate(
        self,
        aggregation_pipeline: list[dict[str, Any]],
        projection_model: type[FindQueryProjectionType] | None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> (
        AggregationQuery[dict[str, Any]]
        | AggregationQuery[FindQueryProjectionType]
    ):
        """
        Run an aggregation pipeline starting from this query's stages and filter.
        """
        check_pipeline(aggregation_pipeline)
        source, ignore_cache, pymongo_kwargs = (
            self._split_scoped_aggregate_options(options)
        )
        from beanie._encryption._rows import refuse_queryable_pipeline

        refuse_queryable_pipeline(source.document_model, aggregation_pipeline)
        stages = source.build_aggregation_pipeline(*aggregation_pipeline)
        derived_options = source._options_of_a_derived_query(
            projection_model, ignore_cache, pymongo_kwargs
        )
        query: AggregationQuery[Any] = source.AggregationQueryType(
            document_model=source.document_model,
            aggregation_pipeline=stages,
            find_query={},
            **derived_options,
        )
        return source._hand_database_to(query).set_session(
            session=source.session
        )

    @overload
    def frame(
        self,
        projection_model: None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> Frame[Any]: ...

    @overload
    def frame(
        self,
        projection_model: type[FindQueryProjectionType],
        **options: Unpack[ScopedAggregateOptions],
    ) -> Frame[FindQueryProjectionType]: ...

    def frame(
        self,
        projection_model: type[FindQueryProjectionType] | None = None,
        **options: Unpack[ScopedAggregateOptions],
    ) -> Frame[Any]:
        """
        Open a Frame (the chainable analysis builder) that begins in the state of
        this query.

        The link lookups come first, then one filter step made of the search
        conditions, then the ordering, the skipped rows and the cap on rows.

        :param projection_model: the model that the results are shaped into
        :param options: options of `ScopedAggregateOptions`: `session`,
            `ignore_cache`, `with_deleted`, `with_children` and driver
            arguments (the last one given wins)
        :return: the Frame, ready for more steps to be chained on it
        """
        source, ignore_cache, pymongo_kwargs = (
            self._split_scoped_aggregate_options(options)
        )
        merged_kwargs = {
            **of_pipeline(source.pymongo_kwargs),
            **pymongo_kwargs,
        }
        frame: Frame[Any] = source._hand_database_to(
            source.FrameType(
                source.document_model,
                projection_model=source._own_projection()
                if projection_model is None
                else projection_model,
                ignore_cache=source.ignore_cache
                if ignore_cache is None
                else ignore_cache,
            )
        ).set_session(session=source.session)
        # the filter of this query already holds what it hides (or not, with
        # `with_deleted=True`)
        frame._prepend_scope = False
        frame = frame._with_spec(
            frame.spec.replace(
                scope=source.spec.scope,
                pymongo_kwargs=merged_kwargs,
            )
        )
        # a search stage has to be the first stage of the pipeline
        frame._stages.extend(source._search_stages())
        if source.spec.fetch_links:
            frame._stages.extend(source._links_pipeline())
            frame.links = False
            # the links are open before every step of the Frame
            frame._opened.update(frame._link_plans())
        conditions = [
            *source.spec.filter,
            *scope_filter(source.document_model, source.spec.scope),
        ]
        if conditions:
            frame = frame.filter(*conditions)
        if source.spec.cut.sort:
            frame = frame.sort(*source.spec.cut.sort)
        if source.spec.cut.skip:
            frame = frame.skip(source.spec.cut.skip)
        if source.spec.cut.limit:
            frame = frame.limit(source.spec.cut.limit)
        return frame

    @property
    def _cache_key(self) -> str:
        return read_cache_key(
            "FindMany",
            self.spec,
            filter_query=self.get_filter_query(),
            projection_model=self.projection_model,
        )

    def _search_cache_key_parts(self) -> list[Any]:
        source = self.spec.source
        if source is None:
            return [None, None]
        return source.cache_key_parts()

    @property
    def _uses_pipeline(self) -> bool:
        """Whether a read of this query goes through the aggregation pipeline
        (links are fetched, or the query has a search stage) and not through
        the plain find, count or distinct of the driver."""
        return self.spec.fetch_links or self._has_search_stage

    async def _for_read(self, *, embed: bool = True) -> Self:
        return (
            await self.resolve_query_text()
            if embed and self._uses_pipeline
            else self
        )

    def _refuse_write_options(
        self, action: str, call: Mapping[str, Any]
    ) -> None:
        super()._refuse_write_options(action, call)
        if self._has_search_stage:
            raise QueryError(
                f"{action}() on a search query: vector_search(), search() "
                "and rank_fusion() select documents in the aggregation "
                "pipeline, and a write is built from the filter alone, so "
                "it would reach documents the search did not return.",
                hint="Read the ids first (to_list), then "
                f"{self.document_model.__name__}.find(In(id, ids)).{action}().",
                code="query_option_refused",
            )

    def _links_pipeline(self) -> list[dict[str, Any]]:
        """The `$lookup` stages that fetch the linked documents."""
        return LookupPipelineBuilder().build(
            self.document_model,
            nesting_depth=self.spec.nesting_depth,
            nesting_depths_per_field=self.spec.nesting_depths_per_field,
            with_deleted=self.spec.scope.shows_deleted,
            with_children=self.spec.scope.with_children,
        )

    def build_aggregation_pipeline(self, *extra_stages: Stage) -> list[Stage]:
        stages = self._search_stages()
        leading_source: list[Stage] = []
        leading_name = None if stages else leading_stage_name(extra_stages)
        if leading_name in METADATA_SOURCE_STAGES:
            return [*extra_stages]
        if leading_name in DOCUMENT_SOURCE_STAGES:
            leading_source = [extra_stages[0]]
            extra_stages = extra_stages[1:]
        texts, others = split_text(self.get_filter_query())
        if texts and (stages or leading_source):
            refuse_misplaced_text()
        if texts:
            stages.append(
                {"$match": texts[0] if len(texts) == 1 else {"$and": texts}}
            )
        match: list[Stage] = (
            [{"$match": others[0] if len(others) == 1 else {"$and": others}}]
            if others
            else []
        )
        sort = self.spec.cut.sort
        cut = self.spec.cut.stages()
        if not self.spec.fetch_links:
            stages.extend([*leading_source, *match, *cut])
        else:
            # The server cannot move a $match on the fetched documents or a
            # $sort across the $lookup stages, so what reads no link goes
            # before them: the root filter always, and the cut
            # too when the sort reads no link either, so that only the rows
            # of the page are looked up.
            links = links_of(
                self.document_model,
                with_children=self.spec.scope.with_children,
            )
            early = [] if links.touches(others) else match
            late = match if not early else []
            cuts_early = not late and not any(
                links.starts(key) for key, _ in sort
            )
            stages.extend(
                [
                    *leading_source,
                    *early,
                    *(cut if cuts_early else []),
                    *self._links_pipeline(),
                    *late,
                    *([] if cuts_early else cut),
                ]
            )
        stages.extend(extra_stages)
        return stages

    async def get_cursor(self) -> OpenCursor:
        return await execute_read(self, "rows")

    def to_pipeline(self) -> list[Stage]:
        """
        The stages that the query sends to read its rows, as a list. Nothing
        is sent. A query without links and without a search stage reads with
        `find`; the list is the pipeline that gives the same rows, with the
        projection of the result model at the end. The list is new on every
        call: change it as you like.

            Item.find(Item.price < 10, fetch_links=True).to_pipeline()

        :return: the stages, as a list of dicts
        :raises QueryError: the text of a vector search is not embedded yet
            (call `await query.resolve_query_text()` first)
        """
        return rows_stages(self)

    @wrap_driver_errors
    async def explain(
        self, verbosity: ExplainVerbosity = "queryPlanner"
    ) -> dict[str, Any]:
        """
        What the server says about reading the rows of the query: the plan of
        the `find` or the `aggregate` that the query sends, which index it
        takes and, with `verbosity="executionStats"`, how many documents it
        read (the query runs then). The answer is the dict of the server,
        as it is. The driver options of the query (`collation`, `hint`,
        `max_time_ms`, `let`, `comment` and the others) and its session are
        used, as in the real read.

            plan = await Item.find(Item.price < 10).explain()
            plan["queryPlanner"]["winningPlan"]["stage"]

        :param verbosity: `queryPlanner`, `executionStats` or
            `allPlansExecution`
        :return: the dict that the server gives
        :raises QueryError: `verbosity` is not one of the three
        """
        check_verbosity(verbosity)
        query = await self.resolve_query_text()
        collection = self._collection()
        with wrapping_unknown_options("explain()", query.spec.pymongo_kwargs):
            answer: dict[str, Any] = await collection.database.command(
                explain_document(
                    plan(query, "rows"), collection.name, verbosity
                ),
                session=self.session,
            )
        return answer

    @wrap_driver_errors
    async def paginate(
        self,
        *,
        limit: int,
        skip: int | None = None,
        cursor: str | None = None,
        after: Any = None,
        count: bool | None = None,
    ) -> Page[FindQueryResultType]:
        """
        One page of the query, as a `Page`. Three modes, use one of them:

        - `skip=`: an offset, for numbered pages. `total` is counted unless
          `count=False`. Slower the deeper the page, MongoDB reads the
          skipped documents.
        - `cursor=`: the `next` of the previous page. Fast on any page, works
          with a sort by fields that hold one value (a list field is refused,
          use `skip=` for it), no `total` unless `count=True`.
        - `after=`: the id of the last document of the previous page. The
          sort values are read from that document (one more query).
          Raises `AnchorNotFoundError` when it is gone.

        The id is added as the last sort key. A query without sort() is
        ordered by _id, it is not an error (paginate is sugar over sort,
        skip and limit). `paginate()` replaces any prior `skip()` or `limit()`
        on the query (latest wins), while `total` counts all documents matching
        the query's filter. The query itself is not changed.

        :raises QueryError: `limit` is less than 1, `skip` is less than 0, or more than one of `skip`, `cursor`
            and `after` is given
        :raises CursorError: `cursor` is not a cursor made by `paginate()`
        """
        if self.spec.on_error is OnError.COLLECT:
            raise QueryError(
                "paginate() cannot be used with on_error=OnError.COLLECT.",
                hint="Use await query.skip(...).limit(...).to_list() to read "
                "a ReadResult(documents, errors).",
            )
        if self.spec.raw:
            raise QueryError(
                "paginate() cannot be used on a raw() query: keyset "
                "pagination requires a typed model.",
                hint="Use await query.raw().skip(...).limit(...).to_list() "
                "for raw paging.",
            )
        return await paginate(
            self,
            limit=limit,
            skip=skip,
            cursor=cursor,
            after=after,
            count=count,
        )

    async def first_or_none(self) -> FindQueryResultType | None:
        if self.spec.on_error is OnError.COLLECT:
            raise QueryError(
                "first_or_none() cannot be used with "
                "on_error=OnError.COLLECT: COLLECT returns a "
                "ReadResult(documents, errors), not a single document.",
                hint="Use await query.limit(1).to_list() to get a "
                "ReadResult, or omit on_error=OnError.COLLECT.",
            )
        found = await self._with_spec(
            self.spec.replace(cut=self.spec.cut.with_limit(1))
        ).to_list()
        return found[0] if found else None

    @wrap_driver_errors
    async def count(self) -> int:
        """
        Count the documents that the query finds.

            total = await Item.find(Item.price < 10).count()

        :return: the number of documents, as an integer; the call is awaited
        """
        return await execute_read(self, "count")

    @wrap_driver_errors
    async def exists(self) -> bool:
        """
        Tell whether the query finds any document at all. The skip and the
        limit of the query count, as they do in `count()`: with three
        matching documents, `skip(3)` gives False.

            has_cheap = await Item.find(Item.price < 10).exists()

        :return: True when at least one document matches, otherwise False; the
            call is awaited
        """
        return await execute_read(self, "exists")

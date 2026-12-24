from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Self,
    TypeVar,
    cast,
)

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.bulk import BulkWriter
from beanie._odm.enums import OnError
from beanie._odm.operators.find.logical import (
    joined_with_and,
    refuse_bools,
)
from beanie._odm.queries.aggregation import AggregationQuery
from beanie._odm.queries.cache_gate import CacheGate
from beanie._odm.queries.database import DatabaseQueryInterface
from beanie._odm.queries.delete import (
    DeleteMany,
    DeleteOne,
    DeleteQuery,
)
from beanie._odm.queries.find.plan import execute_read
from beanie._odm.queries.find.query_path_resolver import QueryPathResolver
from beanie._odm.queries.frame import Frame
from beanie._odm.queries.linked_write import (
    Selection,
    refuse_bulk_writer,
)
from beanie._odm.queries.links import links_of
from beanie._odm.queries.options import ReadSpecFieldsInterface
from beanie._odm.queries.scope import (
    Scope,
    deleted_key_of,
    refuse_restore_without_soft_delete,
    restore_update,
    scope_filter,
    scoped_stored_names,
)
from beanie._odm.queries.session import SessionQueryInterface
from beanie._odm.queries.spec import QuerySpec
from beanie._odm.queries.text_place import check_text_place
from beanie._odm.queries.unawaited import UnawaitedRead
from beanie._odm.queries.update import (
    UpdateMany,
    UpdateOne,
    UpdateQuery,
)
from beanie._odm.queries.update_methods import UpdateQueryInterface
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.driver_options import (
    CURSOR_OPTIONS,
)
from beanie._odm.utils.encoder import Encoder
from beanie._odm.utils.query_checks import (
    IGNORE_CACHE_HINT,
    IGNORE_CACHE_WHY,
    check_projection_model,
    check_raw_and_on_error,
    check_raw_projection,
    refuse_id_in_filter,
    refuse_on_conflict,
    require_bool,
)
from beanie._odm.utils.raw_decode import RawDecoder, raw_decoder_for_read
from beanie._odm.utils.typing import get_model_fields
from beanie.exceptions import (
    QueryError,
)

if TYPE_CHECKING:
    from beanie._odm.actions import AfterWrite
    from beanie._odm.queries.find.many import FindMany
    from beanie.documents import Document

FindQueryProjectionType = TypeVar("FindQueryProjectionType", bound=BaseModel)
FindQueryResultType = TypeVar("FindQueryResultType")
WriteQuery = TypeVar("WriteQuery", bound=UpdateQuery | DeleteQuery)


@dataclass(frozen=True)
class WriteRefusal:
    """An option of a query that has no sense for an update, an upsert or a
    delete: it is refused, not dropped silently.

    :param option: the name of the option, as the error says it
    :param given: whether the query, or the arguments of the write call, have
        the option
    :param why: what is true about the write that makes the option useless
    :param hint: what to do instead
    :param read_step: the first step of a write that runs in two steps reads
        the ids with this option, so there it has a sense
    """

    option: str
    given: Callable[["FindQuery[Any]", Mapping[str, Any]], bool]
    why: str
    hint: str
    read_step: bool = False


# The one list of the options that a write refuses. The docs page
# query-options.md and the matrix of the options say the same.
WRITE_REFUSALS = (
    WriteRefusal(
        "projection_model",
        lambda query, call: query._own_projection() is not None,
        "a write changes whole documents and reads no fields",
        "Leave projection_model out of find(); to see changed fields, read "
        "the rows after the write.",
    ),
    WriteRefusal(
        "ignore_cache",
        lambda query, call: (
            query.spec.ignore_cache or "ignore_cache" in call
        ),
        IGNORE_CACHE_WHY,
        IGNORE_CACHE_HINT,
    ),
    WriteRefusal(
        "max_time_ms",
        lambda query, call: bool(
            {"max_time_ms", "maxTimeMS"} & set(query.pymongo_kwargs)
        ),
        "the driver has no time limit for an update or a delete",
        "Leave max_time_ms out of find(); to limit the time of a "
        "write, await it inside `with pymongo.timeout(seconds):`.",
        read_step=True,
    ),
    WriteRefusal(
        "nesting_depth",
        lambda query, call: (
            query.spec.nesting_depth is not None
            or query.spec.nesting_depths_per_field is not None
        ),
        "a write does not load linked documents, so a depth has no sense",
        "Leave nesting_depth and nesting_depths_per_field out of find().",
        read_step=True,
    ),
    WriteRefusal(
        "batch_size",
        lambda query, call: bool(
            (set(CURSOR_OPTIONS) - {"return_key"}) & set(query.pymongo_kwargs)
        ),
        "a write opens no cursor, so batch_size and the other options of a "
        "cursor have no sense",
        "Leave batch_size, allow_disk_use, no_cursor_timeout and the other "
        "options of a cursor out of find().",
        read_step=True,
    ),
    WriteRefusal(
        "return_key",
        lambda query, call: "return_key" in query.pymongo_kwargs,
        "a write needs the ids of the rows, and the read of the ids would "
        "give the keys of an index instead",
        "Leave return_key out of find().",
    ),
    WriteRefusal(
        "raw",
        lambda query, call: query.spec.raw,
        "a write changes whole documents and reads no raw dicts",
        "Leave raw() out of find() when writing; read raw rows with "
        "find(...).raw().",
    ),
    WriteRefusal(
        "on_error",
        lambda query, call: query.spec.on_error is OnError.COLLECT,
        "a write changes documents and does not parse rows",
        "Leave on_error=OnError.COLLECT out of find() when writing.",
    ),
)


class FindQuery(
    Generic[FindQueryResultType],
    UpdateQueryInterface,
    SessionQueryInterface,
    DatabaseQueryInterface,
    ReadSpecFieldsInterface,
    UnawaitedRead,
):
    """
    Find Query base class
    """

    def _scoped_like_this(self, other: Any) -> Any:
        """`other`, a query of the same model, with the scope of this query."""
        return other._with_spec(other.spec.replace(scope=self.spec.scope))

    def _renamed_names(self) -> dict[str, str]:
        """The names that `distinct` refuses, each with the name that the model
        stores the field under: `id` is stored as `_id`, and the Python name
        of a field with an alias is stored as the alias. A name that is also
        the stored name of a field is not in the table."""
        stored = scoped_stored_names(self.document_model, self.spec.scope)
        renamed = {"id": "_id"}
        for name, info in get_model_fields(self.document_model).items():
            if info.alias and info.alias != name:
                renamed[name] = info.alias
        return {
            name: new for name, new in renamed.items() if name not in stored
        }

    UpdateQueryType: type[UpdateQuery | UpdateMany | UpdateOne] = UpdateQuery
    DeleteQueryType: type[DeleteOne | DeleteMany] = DeleteMany
    AggregationQueryType = AggregationQuery
    FrameType = Frame

    encoders: dict[Any, Callable[[Any], Any]]
    spec: QuerySpec
    # set by the write of a document before it runs the query: the work that
    # follows the write, given to the writer with the operation. None for a
    # plain query.
    _after_write: "AfterWrite | None" = None

    def __init__(self, document_model: type["Document"]):
        settings = document_model.beanie_model.settings
        self.encoders = settings.bson_encoders
        self.document_model = document_model
        self.spec = QuerySpec(projection_model=document_model)
        self._remember_database()

    @property
    def projection_model(self) -> type[BaseModel]:
        return cast(type[BaseModel], self.spec.projection_model)

    def _resolved_filter(
        self, for_write: bool = False
    ) -> list[Mapping[str, Any]]:
        """The criteria of the spec with the paths through links written as
        the database reads them. The spec is not changed: the conditions stay
        as they were given. A write filters the stored documents, where a link
        is a DBRef, so it writes the id of a link as `$id` whatever
        `fetch_links` says."""
        if self.document_model.beanie_links.fields is None:
            return list(self.spec.filter)
        resolver = QueryPathResolver(
            fetch_links=self.spec.fetch_links and not for_write
        )
        return [
            resolver.resolve(criterion, doc=self.document_model)
            if isinstance(criterion, Mapping)
            else criterion
            for criterion in self.spec.filter
        ]

    def _follows_links(self) -> bool:
        """Whether the filter reaches a field of a linked document; a write
        then runs in two steps."""
        links = links_of(
            self.document_model, with_children=self.spec.scope.with_children
        )
        return bool(links) and links.walks_into(
            self.get_filter_query(for_write=True)
        )

    def _as_many(self) -> "FindMany[Any]":
        """The many query that reads for this query (the ids of the first
        step of a write, the rows when links are fetched). A FindOne gives
        the same conditions as a FindMany."""
        raise NotImplementedError

    def _orders_the_write(self) -> bool:
        """Whether the query has sort, skip or limit, which an update or a
        delete of the driver cannot take: the write runs in two steps."""
        return self.spec.cut.is_set

    def _selection(self) -> Selection | None:
        """The first step of a write that cannot run in one command (a
        criterion on a linked field, or sort, skip or limit), or None."""
        through_links = self._follows_links()
        if not (through_links or self._orders_the_write()):
            return None
        return Selection(self._as_many(), through_links)

    def get_filter_query(self, *, for_write: bool = False) -> dict[str, Any]:
        """
        The MongoDB filter of the query.

        A read without `fetch_links` cannot see a field of a linked
        document, so a criterion on one would silently find nothing:
        it is refused with a hint. A write takes the filter with
        `for_write=True`, because it runs such a criterion in two steps.

        :raises QueryError: for a read with a criterion on a field of a
            linked document and no `fetch_links`
        """
        conditions = [
            *self._resolved_filter(for_write),
            *scope_filter(self.document_model, self.spec.scope),
        ]
        if not conditions:
            return {}
        refuse_bools("And", conditions)
        combined_query = joined_with_and(conditions)
        encoded = Encoder(
            custom_encoders=self.encoders, model=self.document_model
        ).encode(combined_query)
        from beanie._encryption._rows import encrypt_filter

        refuse_id_in_filter(
            encoded,
            scoped_stored_names(self.document_model, self.spec.scope),
        )
        encoded = encrypt_filter(self.document_model, encoded)
        check_text_place(encoded)
        if not for_write and not self.spec.fetch_links:
            links = links_of(
                self.document_model,
                with_children=self.spec.scope.with_children,
            )
            crossed = links.crossed_link(encoded) if links else None
            if crossed is not None:
                model_name = self.document_model.__name__
                example = (
                    f"{model_name}.find({model_name}.{crossed}.<field> == "
                    "<value>, fetch_links=True)"
                )
                raise QueryError(
                    "a criterion on a field of a linked document finds "
                    "nothing when the links are not fetched.",
                    hint=f"Add fetch_links=True to the query, for example {example}.",
                )
        return encoded

    def _hand_to_write(self, query: WriteQuery) -> WriteQuery:
        """The database of this query and the options of its filter go to the
        update or the delete made from it. A write with a selection (links,
        sort, skip, limit) reads the ids first, with all the options of the
        query, and writes by those ids, so the options stay with that read. An
        option given in the write call wins over the one of the query."""
        handed = self._hand_database_to(query)
        # the classes the query reads decide which names a write can use
        handed = cast(
            WriteQuery,
            handed._with_spec(handed.spec.replace(scope=self.spec.scope)),
        )
        if handed.selection is not None:
            return handed
        return cast(
            WriteQuery,
            handed._with_spec(
                handed.spec.with_pymongo(
                    {**self.spec.write_options(), **handed.spec.pymongo_kwargs}
                )
            ),
        )

    def _own_projection(self) -> type[BaseModel] | None:
        """The projection model that this query was given, or None when it
        reads whole documents."""
        model = self.spec.projection_model
        return None if model is self.document_model else model

    def _refuse_write_options(
        self, action: str, call: Mapping[str, Any]
    ) -> None:
        """
        Refuse, before anything is sent, an option that has no sense for a
        write. A write is built from the filter alone. `FindMany` adds the
        refusal of a search stage.

        :param action: the write, as the error names it
        :param call: the driver arguments of the write call, where an option
            of the query can be given again
        :raises QueryError: the query or the call has such an option
        :raises UsageError: the call has `on_conflict`, which is gone
        """
        refuse_on_conflict(call, f"{action}()")
        two_steps = self._selection() is not None
        for refusal in WRITE_REFUSALS:
            if refusal.given(self, call) and not (
                two_steps and refusal.read_step
            ):
                raise QueryError(
                    f"{action}() does not take {refusal.option} from the "
                    f"query: {refusal.why}.",
                    hint=refusal.hint,
                    code="query_option_refused",
                )

    def delete(
        self,
        *,
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        hard: bool = False,
        **pymongo_kwargs: Any,
    ) -> DeleteOne | DeleteMany:
        """
        Turn the filter into a delete query.

        When the model uses soft delete the call only flags the rows, and
        `hard=True` erases them physically (on a model without soft delete
        it changes nothing). Whether already flagged rows are matched is set
        by the `with_deleted` option of the query.

        :param session: the client session to run the delete in
        :param bulk_writer: hand the operation to a BulkWriter, which will
            run it later
        :param hard: physically erase the rows, for a model that otherwise
            only flags them
        :param pymongo_kwargs: extra keyword arguments for the pymongo delete
        :return: a DeleteOne or a DeleteMany query that runs when awaited
        """
        require_bool(
            "hard",
            hard,
            hint="Pass hard=True to remove rows permanently, or hard=False to soft-delete.",
        )
        self._refuse_write_options("delete", pymongo_kwargs)
        model = self.document_model
        source = self._keep_session(session=session)
        soft_delete_update = None if hard else model._soft_delete_update()
        keep_filters: list[dict[str, Any]] = []
        writing = source
        if (
            soft_delete_update is not None
            and source.spec.scope.deleted != "hidden"
        ):
            # a soft delete leaves a deleted document as it is, so its
            # deleted mark keeps the time of the first delete: the write
            # leaves the marked rows out. The read of the ids of a two step
            # write (`source`) keeps all the rows the query asked for.
            writing = source._with_spec(
                source.spec.replace(
                    scope=replace(source.spec.scope, deleted="hidden")
                )
            )
            keep_filters = scope_filter(model, Scope(classes=False))
        find_query = writing.get_filter_query(for_write=True)
        query = self.DeleteQueryType(
            document_model=model,
            find_query=find_query,
            bulk_writer=bulk_writer,
            soft_delete_update=soft_delete_update,
            **pymongo_kwargs,
        )
        selection = source._selection()
        if selection is not None:
            query._mark_awaited()  # refused below: not a dropped query
            refuse_bulk_writer(bulk_writer)
            query = query._evolve(
                selection=selection, keep_filters=tuple(keep_filters)
            )
        if self._after_write is not None:
            query = query._evolve(_after_write=self._after_write)
        return source._hand_to_write(query).set_session(session=source.session)

    def _restore_update(self) -> tuple[Self, dict[str, Any]]:
        """
        The query narrowed to the deleted documents (a new query: this one
        stays as it is) and the update that brings them back. Shared by
        `restore()` of FindMany and FindOne.
        """
        refuse_restore_without_soft_delete(self.document_model)
        if not self.spec.scope.shows_deleted:
            raise QueryError(
                "restore() needs a query that sees deleted documents, "
                "write it as find(..., with_deleted=True).restore().",
                hint="Write find(..., with_deleted=True).restore().",
            )
        narrowed = self._with_spec(
            self.spec.replace(scope=replace(self.spec.scope, deleted="only"))
        )
        return narrowed, restore_update(deleted_key_of(self.document_model))

    def project(self, projection_model):
        """
        Set the model that the results of the query are shaped into.

        :param projection_model: the projection model; None removes the
            projection, so the results are documents of the model again
        :return: a new query with the projection set; this one stays as it is
        :raises QueryError: when it is neither a model class nor None
        """
        check_projection_model("project()", projection_model)
        return self._with_spec(
            self.spec.replace(
                projection_model=self.document_model
                if projection_model is None
                else projection_model,
                raw=False,
                raw_projection=None,
            )
        )

    def raw(
        self, projection: Mapping[str, Any] | None = None
    ) -> "FindQuery[dict[str, Any]]":
        """
        Return raw PyMongo dicts from the query without Pydantic parsing or
        Beanie decoding, while keeping ODM filter encoding, soft-delete
        scoping, and class-id scoping.

        :param projection: an optional MongoDB projection dict (such as
            `{"name": 1}` or `{"secret": 0}`), or `None` for the full stored
            document
        :return: a new query returning `dict[str, Any]`; this one stays as it is
        :raises QueryError: when `projection` is not a `Mapping` with `str`
            keys or `None`, or when combined with `on_error=OnError.COLLECT`
        """
        check_raw_projection(projection)
        check_raw_and_on_error(True, self.spec.on_error)
        return cast(
            "FindQuery[dict[str, Any]]",
            self._with_spec(
                self.spec.replace(raw=True, raw_projection=projection)
            ),
        )

    def clear_projection(self) -> Self:
        """Remove the projection: the results are documents of the model
        again. The same as `project(None)`.

        :return: a new query without the projection; this one stays as it is
        """
        return self.project(None)

    def get_projection_model(self) -> type[BaseModel] | None:
        if self.spec.raw:
            return None
        return cast(type[BaseModel], self.projection_model)

    def _on_error(self) -> OnError:
        return self.spec.on_error

    def _raw_decoder(self) -> "RawDecoder | None":
        if self.spec.raw:
            return None
        return raw_decoder_for_read(
            self.projection_model,
            self._collection(),
            self._cache_gate.usable,
        )

    @property
    def _cache_key(self) -> str:
        """The key of the query in the cache of its document."""
        raise NotImplementedError

    @property
    def _cache_gate(self) -> CacheGate:
        return CacheGate(
            self.document_model,
            self._database,
            lambda: self._cache_key,
            ignore_cache=self.ignore_cache,
            session=self.session,
        )

    @property
    def _uses_pipeline(self) -> bool:
        """A query of one document reads with `find`; `FindMany` says when
        its read goes through the pipeline."""
        return False

    async def _for_read(self, *, embed: bool = True) -> Self:
        """The query that a read runs: this one. `FindMany` gives the one
        whose text is embedded when the read goes through the pipeline."""
        return self

    @wrap_driver_errors
    async def count(self) -> int:
        """
        Number of found documents
        :return: int
        """
        return await execute_read(self, "count")

    @wrap_driver_errors
    async def exists(self) -> bool:
        """
        If find query will return anything. With `fetch_links` the conditions
        of a `find_one` may reach the linked documents, so the many query
        answers.

        :return: bool
        """
        return await execute_read(self, "exists")

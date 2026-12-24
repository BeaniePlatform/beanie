import re
from abc import abstractmethod
from collections.abc import Callable, Generator, Mapping, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, cast

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.errors import DuplicateKeyError
from pymongo.results import UpdateResult

from beanie._odm.bulk import BulkWriter, WriterResult
from beanie._odm.database_context import adopt
from beanie._odm.embedding import warn_if_embedding_goes_stale
from beanie._odm.fields import WriteRules
from beanie._odm.operators.compile import compile_node
from beanie._odm.operators.update import BaseUpdateOperator
from beanie._odm.queries.capabilities import refuse_write
from beanie._odm.queries.database import DatabaseQueryInterface
from beanie._odm.queries.linked_write import Selection, refuse_bulk_writer
from beanie._odm.queries.scope import scoped_stored_names
from beanie._odm.queries.session import SessionQueryInterface
from beanie._odm.queries.spec import QuerySpec
from beanie._odm.queries.unawaited import NoTruthValue, UnawaitedWatch
from beanie._odm.queries.update_methods import (
    UpdateQueryInterface,
)
from beanie._odm.utils.encoder import Encoder
from beanie._odm.utils.parsing import parse_obj
from beanie._odm.utils.query_checks import (
    refuse_agg_expr,
    refuse_id_in_update,
    refuse_ignore_cache,
    refuse_on_conflict,
)
from beanie._odm.utils.stored_walk import check_written_update
from beanie._odm.utils.update_checks import (
    check_update_expressions,
    refuse_no_change,
)
from beanie.exceptions import UpdateError

if TYPE_CHECKING:
    from beanie._odm.actions import AfterWrite
    from beanie.documents import Document


def _writer_result(update_result: Any) -> Any:
    """The driver result of an update as a `WriterResult`; a document, or None
    for a queued update, stays as it is."""
    if isinstance(update_result, UpdateResult):
        return WriterResult.from_update(update_result)
    return update_result


class UpdateResponse(StrEnum):
    UPDATE_RESULT = "UPDATE_RESULT"  # PyMongo update result
    OLD_DOCUMENT = "OLD_DOCUMENT"  # Original document
    NEW_DOCUMENT = "NEW_DOCUMENT"  # Updated document


def _update_response_of(value: Any) -> UpdateResponse | None:
    """
    Turn the `response_type` that a caller gave into a member.

    A member, or a text equal to the value of a member, is accepted; None
    stays None. Anything else raises before a request goes to the database.
    """
    if value is None or isinstance(value, UpdateResponse):
        return value
    if isinstance(value, str):
        try:
            return UpdateResponse(value)
        except ValueError:
            pass
    raise UpdateError(
        "response_type must be a member of UpdateResponse or the text of "
        f"one, got {value!r}",
        hint="Pass UpdateResponse.NEW_DOCUMENT, UpdateResponse.OLD_DOCUMENT or UpdateResponse.UPDATE_RESULT.",
    )


def _refuse_for_the_queue(
    pymongo_kwargs: Mapping[str, Any], response_type: object
) -> None:
    """What `UpdateOne` of the driver cannot do, said at the call."""
    given = {
        "projection": "projection" in pymongo_kwargs,
        "response_type": response_type is not None,
    }
    for name, present in given.items():
        if present:
            raise UpdateError(
                f"{name} is not for an update queued on a bulk writer",
                hint="A queued update gives nothing back; leave "
                f"{name} out, or run the update without bulk_writer.",
            )
    sort = pymongo_kwargs.get("sort")
    if sort is not None and not isinstance(sort, Mapping):
        raise UpdateError(
            "sort of an update queued on a bulk writer must be a mapping",
            hint='Write sort={"age": 1}, not a list of pairs, when '
            "you use bulk_writer.",
        )


_FILTER_NAME = re.compile(r"\$\[([a-z][A-Za-z0-9]*)\]")
_LOGICAL = ("$and", "$or", "$nor")


def _identifiers_of(array_filter: Any) -> set[str]:
    """The names that one array filter defines: the first part of each key
    (`{"c.number": 1}` defines `c`), also inside `$and`, `$or`, `$nor`."""
    found: set[str] = set()
    if not isinstance(array_filter, Mapping):
        return found
    for key, value in array_filter.items():
        if key in _LOGICAL and isinstance(value, list | tuple):
            for inner in value:
                found |= _identifiers_of(inner)
        else:
            found.add(str(key).split(".", 1)[0])
    return found


def _refuse_unfiltered_names(
    args: Sequence[Mapping[str, Any]], pymongo_kwargs: Mapping[str, Any]
) -> None:
    """A path with `$[name]` (`where(Order.cards, "c")`) needs an array filter
    that defines `name`; the database refuses it late and with its own text,
    so it is checked before the request. It runs where the request is built,
    with the arguments of all the chained `update()` calls (including filters
    supplied by later chained calls)."""
    used: set[str] = set()
    for expression in args:
        if not isinstance(expression, Mapping):
            continue  # a pipeline update: a list of stages
        for body in expression.values():
            if isinstance(body, Mapping):
                for path in body:
                    used.update(_FILTER_NAME.findall(str(path)))
    if not used:
        return
    given = pymongo_kwargs.get("array_filters")
    if given is None:
        given = []
    elif not isinstance(given, list):
        raise UpdateError(
            f"array_filters must be a list of filters, got "
            f"{type(given).__name__}",
            hint='Write array_filters=[{"c.number": {"$gt": 4}}], a list '
            "with one filter for each name.",
        )
    defined: set[str] = set()
    for array_filter in given:
        defined |= _identifiers_of(array_filter)
    missing = sorted(used - defined)
    if missing:
        names = ", ".join(repr(name) for name in missing)
        raise UpdateError(
            f"the update names {names} with where(), but array_filters "
            "has no filter for it",
            hint='Pass array_filters=[{"c.number": {"$gt": 4}}] for '
            'where(Order.cards, "c"): the key starts with the name.',
        )


def refuse_update_call(
    existing: Sequence[Mapping[str, Any]],
    args: Sequence[Mapping[str, Any]],
    pymongo_kwargs: Mapping[str, Any],
    *,
    queued: bool,
    one: bool,
    response_type: object = None,
) -> None:
    """Refuse a wrong `update()` at the call, before a request is sent.

    :param existing: the changes the query already has
    :param args: the changes of this call
    :param pymongo_kwargs: the driver arguments of this call
    :param queued: the operation goes to a bulk writer
    :param one: the query updates one document (`find_one`)
    :param response_type: the `response_type` of the call, if one was given
    :raises UpdateError: no change at all, a change that is not an update,
        `response_type` on a query of many documents, `return_document`
    """
    refuse_on_conflict(pymongo_kwargs, "update()")
    refuse_ignore_cache(pymongo_kwargs, "update")
    check_update_expressions(list(args))
    refuse_no_change([*existing, *args])
    if not one and "response_type" in pymongo_kwargs:
        raise UpdateError(
            "response_type is not for an update of many documents",
            hint="Use find_one(...).update(..., response_type=...) to get "
            "the document back.",
        )
    if "return_document" in pymongo_kwargs:
        raise UpdateError(
            "return_document is not an argument of update()",
            hint="Pick the document that comes back with response_type "
            "(OLD_DOCUMENT or NEW_DOCUMENT).",
        )
    if queued and one:
        _refuse_for_the_queue(pymongo_kwargs, response_type)


def merge_operators(
    query: dict[str, Any], expression_query: Mapping[str, Any]
) -> None:
    """
    Add the operators of one update expression to `query`. Two expressions
    of the same operator (two `Set`, two `Inc`) are merged field by field,
    and when both touch the same field the later one wins.
    """
    for operator, fields in expression_query.items():
        current = query.get(operator)
        if isinstance(current, dict) and isinstance(fields, Mapping):
            query[operator] = {**current, **fields}
        else:
            query[operator] = fields


class UpdateQuery(
    UnawaitedWatch,
    UpdateQueryInterface,
    SessionQueryInterface,
    DatabaseQueryInterface,
    NoTruthValue,
):
    """
    The shared base of the update queries.

    It holds the search criteria, the update expressions and the options of a
    pending update. More changes are added to it with `update` calls, and the
    update runs when the query is awaited.
    """

    bulk_writer: BulkWriter | None
    encoders: dict[Any, Callable[[Any], Any]]
    find_query: Mapping[str, Any]
    update_expressions: tuple[Mapping[str, Any], ...]
    upsert_insert_doc: "Document | None"
    # set when the update already carries the new revision (the update of a
    # document does it itself, with the check of the old one)
    _revised: bool = False

    def __init__(
        self,
        document_model: type["Document"],
        find_query: Mapping[str, Any],
    ):
        refuse_write(document_model, "update")
        self.document_model = document_model
        self.find_query = find_query
        self.update_expressions = ()
        self.bulk_writer = None
        self.upsert_insert_doc = None
        self.encoders = document_model.beanie_model.settings.bson_encoders
        self.selection: Selection | None = None
        self._after_write: AfterWrite | None = None
        self.spec = QuerySpec()
        self._remember_database()
        self._start_watch()

    async def _write_filter(self, first_only: bool) -> Mapping[str, Any]:
        """The filter of the write. With a selection (links, or sort, skip,
        limit) the ids are read first and the write is by them; the query
        itself is not changed, so awaiting it again reads the ids again."""
        if self.selection is None:
            return self.find_query
        ids = await self.selection.ids(self.session, first_only=first_only)
        return self.selection.write_filter(self.find_query, ids)

    def _write_kwargs(self) -> dict[str, Any]:
        """The driver arguments of the write: the collation of the selection
        (the filter is repeated with it) and the ones of the write call."""
        selected = (
            {} if self.selection is None else self.selection.write_kwargs()
        )
        return {**selected, **self.pymongo_kwargs}

    # whether the update reaches every row that matches (UpdateMany) or the
    # first one only (UpdateOne)
    _many: ClassVar[bool]
    # the answer of the awaited update; only UpdateOne can ask for a document
    response_type: UpdateResponse = UpdateResponse.UPDATE_RESULT

    async def _update(self) -> "UpdateResult | BaseModel | None":
        _refuse_unfiltered_names(
            [e for e in self.update_expressions if isinstance(e, Mapping)],
            self.pymongo_kwargs,
        )
        many = self._many
        if many:
            from beanie._encryption._rows import refuse_queryable_many

            refuse_queryable_many(self.document_model)
        find_query = await self._write_filter(first_only=not many)
        kwargs = self._write_kwargs()
        if self.bulk_writer is not None:
            self.bulk_writer._add_operation(
                self.document_model,
                self._gateway.update_operation(
                    find_query,
                    self._write_update(),
                    many=many,
                    call="update()",
                    options=self.pymongo_kwargs,
                    **kwargs,
                ),
                session=self.session,
                database=self._database,
                after=self._after_write,
                call="update()",
                options=self.pymongo_kwargs,
            )
            return None
        if self.response_type is not UpdateResponse.UPDATE_RESULT:
            return await self._find_and_update(find_query, kwargs)
        return await self._gateway.update(
            find_query,
            self._write_update(),
            many=many,
            session=self.session,
            call="update()",
            options=self.pymongo_kwargs,
            **kwargs,
        )

    async def _find_and_update(
        self, find_query: Mapping[str, Any], kwargs: Mapping[str, Any]
    ) -> "BaseModel | None":
        raise NotImplementedError  # only UpdateOne asks for a document

    def _check_on_insert(self, on_insert: Any) -> None:
        """`on_insert` must be a document of the model, checked when upsert()
        is called: nothing else can be inserted, and a missing one would
        turn the upsert into a plain update without a word."""
        if not isinstance(on_insert, self.document_model):
            raise UpdateError(
                f"on_insert must be an instance of "
                f"{self.document_model.__name__}, got "
                f"{type(on_insert).__name__}: pass the document to insert "
                "when no row matches, or use update() for a plain update",
                hint="Pass a document of the model: upsert(..., on_insert=Model(...)).",
            )

    def _refuse_upsert_in_queue(self) -> None:
        # The insert of an upsert is decided from the result of the update. A
        # queued operation has no result, so it would insert twice or never.
        # Nothing has been queued yet when this raises.
        if self.bulk_writer is not None and self.upsert_insert_doc is not None:
            raise UpdateError(
                "upsert with on_insert cannot be used with a bulk_writer: "
                "the insert depends on the result of the update, which a "
                "queued operation does not have. Run the upsert without the "
                "bulk_writer, or queue a plain update and an insert yourself.",
                hint="Run the upsert without the bulk_writer, or queue an update and an insert yourself.",
            )

    def _insert_upsert_doc(self, doc: "Document") -> Generator[Any, None, Any]:
        # Shared by UpdateMany/UpdateOne.__await__ once they've decided
        # the update matched nothing and this upsert should fall back to
        # an insert - what counts as "matched nothing" differs between
        # them, but the insert itself doesn't.
        return self._insert_or_update(doc).__await__()

    async def _insert_or_update(self, doc: "Document") -> WriterResult:
        try:
            inserted = await doc._insert_run(
                link_rule=WriteRules.DO_NOTHING,
                session=self.session,
                skip_actions=None,
                skip_actions_on=None,
                database=self._database,
            )
            return WriterResult(
                inserted_count=None,
                matched_count=0,
                modified_count=0,
                deleted_count=None,
                upserted_count=1,
                upserted_id=inserted.id,
            )
        except DuplicateKeyError:
            # Another call inserted the document between our update and this
            # insert. Update it now. If the update still matches
            # nothing, the duplicate was not the document of this upsert
            # (another unique index), so the error stands.
            if self.session is not None and self.session.in_transaction:
                raise
            retried = await self._update()
            if self._matched_nothing(retried):
                raise
            return cast(WriterResult, _writer_result(retried))

    @abstractmethod
    def _matched_nothing(self, update_result: Any) -> bool:
        """Whether the result of `_update()` says that nothing matched."""

    @property
    def update_query(self) -> dict[str, Any]:
        """The update as it is sent, encoded. Reading it has no side effect:
        the warning about a stale embedding is given when the update runs."""
        query: dict[str, Any] | list[Any] | None = None
        for expression in self.update_expressions:
            if isinstance(expression, (BaseUpdateOperator, dict)):
                if query is None:
                    query = {}
                if isinstance(query, list):
                    raise UpdateError(
                        "Wrong expression type",
                        hint="Do not mix update operators such as Set(...) with a list of pipeline stages in one update.",
                    )
                expression_query = (
                    compile_node(expression, "update")
                    if isinstance(expression, BaseUpdateOperator)
                    else expression
                )
                merge_operators(query, expression_query)
            elif isinstance(expression, list):
                if query is None:
                    query = []
                if isinstance(query, dict):
                    raise UpdateError(
                        "Wrong expression type",
                        hint="Do not mix update operators such as Set(...) with a list of pipeline stages in one update.",
                    )
                # expression is declared as Mapping[str, Any] (the
                # common type across every other branch here), but at
                # runtime this branch's isinstance already confirmed
                # it's actually a list of pipeline-stage dicts.
                refuse_agg_expr(expression)
                query.extend(expression)
            else:
                raise UpdateError(
                    "Wrong expression type",
                    hint="Pass update operators such as Set({...}), a dict, or a list of pipeline stages.",
                )
        encoded = Encoder(
            custom_encoders=self.encoders, model=self.document_model
        ).encode(query)
        refuse_id_in_update(
            [encoded],
            scoped_stored_names(self.document_model, self.spec.scope),
        )
        check_written_update(self.document_model, encoded)
        from beanie._encryption._rows import refuse_encrypted_update

        refuse_encrypted_update(self.document_model, encoded)
        return encoded

    def _write_update(self) -> Any:
        """The update that is sent: the update of the query and, for a model
        with a revision, the new revision."""
        query = self.update_query
        warn_if_embedding_goes_stale(self.document_model, query)
        if self._revised:
            return query
        return self._gateway.revised(query)

    def __await__(
        self,
    ) -> Generator[Any, None, "WriterResult | Document | None"]:
        """
        Run the update when the query is awaited and give its outcome.

        The outcome is a `WriterResult` (`raw` is the pymongo update result),
        or None when the operation was queued on a bulk writer instead. With
        `response_type` set to the old or the new document (`UpdateOne` only),
        it is that document when a row matched, or None when nothing matched.
        When `on_insert` was given and nothing matched, the document is
        inserted and a `WriterResult` with `upserted_id` set to its id is
        returned.

        :return: a `WriterResult`, a document (the old or the new one when
            `response_type` matched), or None
        """
        self._mark_awaited()
        self._refuse_upsert_in_queue()
        update_result = yield from self._update().__await__()
        doc = self.upsert_insert_doc
        if doc is not None and self._matched_nothing(update_result):
            return (yield from self._insert_upsert_doc(doc))
        # a document comes back only from `_find_and_update` of `UpdateOne`
        return cast(
            "WriterResult | Document | None", _writer_result(update_result)
        )


class UpdateMany(UpdateQuery):
    """
    A pending update of every document that matches the search criteria.

    It runs when the query is awaited.
    """

    _many = True

    def update(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,
    ) -> "UpdateMany":
        """
        Return a new `UpdateMany` extending the update expressions with `*args`.
        """
        source = self._keep_session(session=session)
        source._mark_awaited()
        resolved_bulk = bulk_writer if bulk_writer else source.bulk_writer
        if source.selection is not None:
            refuse_bulk_writer(resolved_bulk)
        refuse_update_call(
            source.update_expressions,
            args,
            pymongo_kwargs,
            queued=resolved_bulk is not None,
            one=False,
        )
        return source._evolve(
            update_expressions=(*source.update_expressions, *args),
            bulk_writer=resolved_bulk,
            spec=source.spec.with_pymongo(pymongo_kwargs),
        )

    def upsert(
        self,
        *args: Mapping[str, Any],
        on_insert: "Document",
        session: AsyncClientSession | None = None,
        **pymongo_kwargs: Any,
    ) -> "UpdateMany":
        """
        Return a new `UpdateMany` configured with `on_insert` fallback.
        """
        self._mark_awaited()
        self._check_on_insert(on_insert)
        return self.update(*args, session=session, **pymongo_kwargs)._evolve(
            upsert_insert_doc=on_insert
        )

    def update_many(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        **pymongo_kwargs: Any,  # extra driver options forwarded to update()
    ):
        """
        Alias for `update()`.
        """
        return self.update(
            *args,
            session=session,
            bulk_writer=bulk_writer,
            **pymongo_kwargs,
        )

    def _matched_nothing(self, update_result: Any) -> bool:
        return update_result is not None and update_result.matched_count == 0


class UpdateOne(UpdateQuery):
    """
    A pending update of one document, the first that matches the search
    criteria.

    It runs when the query is awaited.
    """

    _many = False

    def __init__(self, *args: Any, **pymongo_kwargs: Any):
        super().__init__(*args, **pymongo_kwargs)
        # False for the update a document makes on itself: the returned copy
        # is merged into that document and thrown away, a snapshot of it
        # would be a wasted encode.
        self.snapshot_result = True

    def update(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        response_type: UpdateResponse | None = None,
        **pymongo_kwargs: Any,
    ) -> "UpdateOne":
        """
        Return a new `UpdateOne` extending the update expressions with `*args`.
        """
        coerced = _update_response_of(response_type)
        source = self._keep_session(session=session)
        source._mark_awaited()
        resolved_bulk = bulk_writer if bulk_writer else source.bulk_writer
        if source.selection is not None:
            refuse_bulk_writer(resolved_bulk)
        effective_response = (
            coerced if coerced is not None else source.response_type
        )
        queued_response = (
            coerced
            if coerced is not None
            else (
                None
                if source.response_type is UpdateResponse.UPDATE_RESULT
                else source.response_type
            )
        )
        merged_kwargs = {**source.pymongo_kwargs, **pymongo_kwargs}
        refuse_update_call(
            source.update_expressions,
            args,
            merged_kwargs,
            queued=resolved_bulk is not None,
            one=True,
            response_type=queued_response,
        )
        return source._evolve(
            update_expressions=(*source.update_expressions, *args),
            response_type=effective_response,
            bulk_writer=resolved_bulk,
            spec=source.spec.with_pymongo(pymongo_kwargs),
        )

    def upsert(
        self,
        *args: Mapping[str, Any],
        on_insert: "Document",
        session: AsyncClientSession | None = None,
        response_type: UpdateResponse | None = None,
        **pymongo_kwargs: Any,
    ) -> "UpdateOne":
        """
        Return a new `UpdateOne` configured with `on_insert` fallback.
        """
        self._mark_awaited()
        self._check_on_insert(on_insert)
        return self.update(
            *args,
            response_type=response_type,
            session=session,
            **pymongo_kwargs,
        )._evolve(upsert_insert_doc=on_insert)

    def update_one(
        self,
        *args: Mapping[str, Any],
        session: AsyncClientSession | None = None,
        bulk_writer: BulkWriter | None = None,
        response_type: UpdateResponse | None = None,
        **pymongo_kwargs: Any,
    ):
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

    async def _find_and_update(
        self, find_query: Mapping[str, Any], kwargs: Mapping[str, Any]
    ) -> "BaseModel | None":
        """The update that gives back the document, as it was before or as
        it is after."""
        after = self.response_type is not UpdateResponse.OLD_DOCUMENT
        from beanie._encryption._rows import refuse_returned_update

        refuse_returned_update(self.document_model, after)
        result = await self._gateway.find_and_update(
            find_query,
            self._write_update(),
            after=after,
            session=self.session,
            call="update()",
            options=self.pymongo_kwargs,
            **kwargs,
        )
        if result is not None:
            parsed = parse_obj(
                self.document_model, result, track=self.snapshot_result
            )
            adopt(parsed, self._database)
            return parsed
        return None

    def _matched_nothing(self, update_result: Any) -> bool:
        if self.response_type is UpdateResponse.UPDATE_RESULT:
            return (
                isinstance(update_result, UpdateResult)
                and update_result.matched_count == 0
            )
        return update_result is None

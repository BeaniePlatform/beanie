"""The write operations of the data service.

Every write is a call on the model of the collection, as the application
makes it, in one of two ways. By query, update, delete and restore are the
`update`, `delete` and `restore` of `Model.find(filter)`: they write a new
revision, reset the cache of the model and run no hook and no validation of
the model (a write by filter and operators). By object, the documents are
loaded as instances and written with the calls of the model (`insert`,
`save_changes`, `delete`, `restore`): its hooks run where the `run_hooks` of
the collection is on and are skipped where it is off (the answer says so), it
validates as its own settings say and a stale revision is refused. The caps, the plan, the journal and
the audit are the same for both ways. A collection without a model is
refused. The operations are reached through `DataService`, the one door.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.errors import BulkWriteError, OperationFailure, PyMongoError

from beanie._codec.ejson import from_ejson
from beanie._modes import Way
from beanie._odm import binding
from beanie._odm.actions import EventTypes, HookErrorHandler, SkipActionsOn
from beanie._odm.bulk import WriterResult
from beanie._odm.database_context import bound_to
from beanie._odm.operators.update.general import Set as SetOperator
from beanie._odm.operators.update.general import Unset
from beanie._odm.persistence import _ConditionNotMetError, update_row
from beanie._odm.queries.find.many import FindMany
from beanie._odm.revision import revision_key_of
from beanie._odm.row_gateway import RowGateway
from beanie._odm.state import encode_tree
from beanie._odm.utils.declared_fields import undeclared_names
from beanie._odm.utils.parsing import (
    class_key_of,
    class_of_row,
    parse_obj,
)
from beanie._odm.utils.stored_walk import convert_stored
from beanie._odm.write_call import WriteCall, run_write
from beanie._rights import Right
from beanie._sensitive import hidden_paths
from beanie.database import Database
from beanie.exceptions import (
    AccessError,
    DocumentNotFoundError,
    ExpectedCountError,
    HookError,
    PolicyError,
    RevisionChangedError,
    RevisionConflictError,
    StateError,
    StoredDataError,
    StoredValueError,
    UnknownClassValueError,
    UpdateError,
)
from beanie.platform.access._cost_gate import check_skip, write_cost
from beanie.platform.access._results import WriteResult
from beanie.platform.access._scoped import scoped_find
from beanie.platform.access._shape import (
    _change_detail,
    _field_names,
    _ids_detail,
    _overlap,
    _sort_spec,
    _updated_paths,
)
from beanie.platform.access._validate import validate_update
from beanie.platform.explore._cost import Cost

if TYPE_CHECKING:
    from beanie.documents import Document
    from beanie.platform.access._service import DataService

_T = TypeVar("_T")

BY_QUERY_NOTE = "hooks and model validation did not run (a write by query)"
BY_OBJECT_NOTE = (
    "the documents were written as objects: the hooks of the model ran and "
    "it validated as its own settings say"
)
PLAN_NOTE = "a plan runs no hook and writes nothing"
HOOKS_OFF_NOTE = (
    "run_hooks is off for this collection: the model was built and "
    "validated, its hooks did not run"
)


def _object_note(skipped: SkipActionsOn | None) -> str:
    """What a write by object says of its hooks."""
    return BY_OBJECT_NOTE if skipped is None else HOOKS_OFF_NOTE


def _written_count(error: PyMongoError) -> int | None:
    """How many documents a failed bulk write had written before it failed
    (an ordered insert stops at the first bad document)."""
    details = getattr(error, "details", None)
    if isinstance(details, Mapping):
        written = details.get("nInserted")
        if isinstance(written, int):
            return written
    return None


class _RowId(BaseModel):
    """The id of a row: what a write reads before it changes the rows."""

    model_config = ConfigDict(extra="ignore")

    id: Any = Field(alias="_id")


def _bulk_written(
    problem: Exception, documents: Sequence[Document]
) -> tuple[int, list[Any]] | None:
    """What an insert wrote before a `BulkWriteError`: the documents that were
    not refused, by id (a written document has its id)."""
    if not isinstance(problem, BulkWriteError):
        return None
    errors = problem.details.get("writeErrors", ())
    # the insert is ordered: it stopped at the first refused document, and
    # everything before it was written
    first = min(
        (int(error["index"]) for error in errors), default=len(documents)
    )
    written = [item.id for item in documents[:first] if item.id is not None]
    return int(problem.details.get("nInserted", len(written))), written


def _assignable(model: type[Document], name: str) -> bool:
    """Whether a change may assign `name` on `model`: a field it declares or,
    for a model that keeps extra fields, a name that is plain data."""
    return name in model.model_fields or not (
        hasattr(model, name) or name.startswith(("_", "$")) or "." in name
    )


class Writes:
    """The write operations of a `DataService`.

    A view of one service, built per call by the service: it holds no state
    of its own, so a copy of the service made by `for_request`
    writes as itself. The checks, the journal and the audit are the
    service's own.
    """

    def __init__(self, service: DataService) -> None:
        self._service = service

    # ------------------------------------------------------------- the model

    def _model(self, collection: str) -> type[Document]:
        """The model a write goes through; a collection without one is
        refused (a write is made as the application makes it)."""
        model = self._service.models.get(collection)
        if model is None:
            raise PolicyError(
                f"the collection '{collection}' has no model, so it cannot "
                "be written",
                hint="Make a model for it with beanie generate and start the "
                "server with --models, or write it from your application.",
            )
        return model

    @staticmethod
    def _refuse_revision_in_insert(
        model: type[Document], data: Mapping[str, Any]
    ) -> None:
        """The revision of a model is Beanie's: a document to insert that
        carries the key of it is refused (a model with no revision would drop
        it without a word, one with a revision would replace it)."""
        key = revision_key_of(model)
        if key in data:
            raise PolicyError(
                f"an insert cannot carry {key}, the key of the revision of "
                "a document: Beanie writes the first revision itself",
                hint=f"Remove {key} from the document to insert.",
            )

    def _refuse_revision_write(
        self, model: type[Document], changes: Mapping[str, Any]
    ) -> None:
        """The revision of a model is Beanie's: an update that
        writes it is refused as a refusal of the request, before any count
        or journal entry."""
        try:
            RowGateway(model, self._service.database).revised(changes)
        except UpdateError as refusal:
            raise PolicyError(
                str(refusal), hint=refusal.beanie_hint
            ) from refusal

    @staticmethod
    def _refuse_class_key_write(
        model: type[Document], changes: Mapping[str, Any]
    ) -> None:
        """The class key of an inheritance family cannot be changed: an
        update or change that writes it is refused before any count or
        journal entry."""
        key = class_key_of(model)
        if key is None:
            return
        if any(_overlap(path, key) for path in _updated_paths(changes)):
            raise PolicyError(
                f"the class key '{key}' cannot be changed",
                hint=f"Leave '{key}' out of the update: the class of a "
                "document is set when it is inserted.",
            )

    @staticmethod
    def _refuse_undeclared(
        models: Sequence[type[Document]],
        documents: Sequence[Mapping[str, Any]],
    ) -> None:
        """A key that none of the models declares would be dropped by the
        model without a word: it is refused and named, unless the model keeps
        extra fields. The key that names the class of a family is not a
        field."""
        keys = [key for item in documents for key in item]
        refused = [
            undeclared_names(
                model, [k for k in keys if k != class_key_of(model)]
            )
            for model in models
        ]
        unknown = [
            name for name in refused[0] if all(name in r for r in refused)
        ]
        if unknown:
            raise PolicyError(
                f"undeclared fields: {', '.join(unknown)}",
                hint="Write only the fields the model declares, or declare "
                "the field on the model.",
            )

    @staticmethod
    def _class_of(
        collection: str, model: type[Document], data: Mapping[str, Any]
    ) -> type[Document]:
        """The class a document to insert belongs to, by its class id; an id
        no class of the family has is refused with the ids that exist."""
        try:
            return cast("type[Document]", class_of_row(model, data))
        except UnknownClassValueError as error:
            family = binding.family_of(model)
            key = class_key_of(model)
            known = ", ".join([str(family.class_id), *family.children])
            raise PolicyError(
                f"the class id {data.get(str(key))!r} is not a class of "
                f"'{collection}'",
                hint=f"Use one of the class ids: {known}; or leave "
                f"'{key}' out to write the root class.",
            ) from error

    async def _classes_reached(
        self,
        model: type[Document],
        prepared: Mapping[str, Any],
    ) -> list[type[Document]]:
        """The classes of the documents a filter reaches (the class of a
        document is the one its class id names; a plain model has one)."""
        key = class_key_of(model)
        if key is None:
            return [model]
        query = scoped_find(
            self._service.database,
            model,
            prepared,
            with_deleted=False,
            max_time_ms=self._service.policy.max_time_ms,
        )
        values = await query.distinct(key)
        return list(
            dict.fromkeys(
                class_of_row(model, {key: value}) for value in values
            )
        )

    # ------------------------------------------------------- count and ids

    async def _guard(
        self,
        collection: str,
        model: type[Document],
        selecting: Mapping[str, Any],
        *,
        with_deleted: bool,
        many: bool,
        expected: int | None,
        operation: str,
        asked: Mapping[str, Any],
    ) -> tuple[int, Cost]:
        """
        Count what a write would touch and refuse when it is too much.

        The plan of the filter is checked first, like the plan of a query: a
        policy may refuse a write that reads all of a big collection. `asked`
        is the filter the person gave (an empty one is refused).
        """
        svc = self._service
        policy = svc.policy
        if not asked and not policy.allow_unbounded_write:
            raise PolicyError(
                "an empty filter would change every document",
                hint="Give a filter, or have the policy allow unbounded "
                "writes.",
            )
        counting = scoped_find(
            self._service.database,
            model,
            selecting,
            with_deleted=with_deleted,
            max_time_ms=policy.max_time_ms,
            ignore_cache=True,
        )
        cost = await write_cost(
            Database(svc.database),
            policy,
            collection,
            model,
            counting,
            operation,
        )
        cap = None if policy.allow_unbounded_write else policy.max_affected + 1
        count = await (
            counting if cap is None else counting.limit(cap)
        ).count()
        if cap is not None and count >= cap:
            raise PolicyError(
                f"the filter matches more than {policy.max_affected} "
                "documents, which is the most one write may change",
                hint="Narrow the filter, or write in several steps.",
            )
        if expected is not None and count != expected:
            raise ExpectedCountError(expected, count)
        if not many and count > 1:
            raise PolicyError(
                f"the filter matches {count} documents but only one is "
                "to be changed",
                hint="Narrow the filter (for example by _id), or set many "
                "to change all of them.",
            )
        return count, cost

    async def _ids(
        self,
        model: type[Document],
        selecting: Mapping[str, Any],
        *,
        with_deleted: bool,
        many: bool,
    ) -> list[Any]:
        """The ids a write is about to touch (the guard bounded their number)."""
        policy = self._service.policy
        found = scoped_find(
            self._service.database,
            model,
            selecting,
            with_deleted=with_deleted,
            max_time_ms=policy.max_time_ms,
            ignore_cache=True,
        )
        found = (
            found.limit(policy.max_affected + 1)
            if many
            else found.sort("_id").limit(1)
        )
        return [row.id for row in await found.project(_RowId).to_list()]

    async def _stored_document(
        self,
        model: type[Document],
        selecting: Mapping[str, Any],
        *,
        with_deleted: bool,
    ) -> dict[str, Any] | None:
        """The one stored document a write of one is about to touch, as it
        is stored (the journal keeps its field names, never its values)."""
        rows = (
            await scoped_find(
                self._service.database,
                model,
                selecting,
                with_deleted=with_deleted,
                max_time_ms=self._service.policy.max_time_ms,
                ignore_cache=True,
            )
            .sort("_id")
            .limit(1)
            .raw(None)
            .to_list()
        )
        return rows[0] if rows else None

    async def _write_rows(
        self,
        collection: str,
        model: type[Document],
        prepared: Mapping[str, Any],
        selecting: Mapping[str, Any],
        *,
        operation: str,
        action: str,
        many: bool,
        expected_count: int | None,
        dry_run: bool,
        with_deleted: bool,
        detail: Mapping[str, Any],
        write: Callable[[FindMany[Any]], Awaitable[object]],
        affected_by: Callable[[WriterResult], int | None],
        notes: tuple[str, ...],
        warnings: tuple[str, ...] = (),
        way: Way = Way.QUERY,
        partial: Callable[[Exception], tuple[int, Sequence[Any]] | None]
        | None = None,
    ) -> WriteResult:
        """The steps every write shares, by query or by object: count under
        the caps, the ids, the plan of a dry run, the journal entry around
        the write of the model, and the answer. `partial` says what a write
        by object had written when it broke off."""
        svc = self._service
        matched, cost = await self._guard(
            collection,
            model,
            selecting,
            with_deleted=with_deleted,
            many=many,
            expected=expected_count,
            operation=operation,
            asked=prepared,
        )
        ids = await self._ids(
            model, selecting, with_deleted=with_deleted, many=many
        )
        if dry_run or matched == 0:
            return WriteResult(
                operation,
                matched,
                0,
                dry_run=dry_run,
                ids=ids,
                notes=(PLAN_NOTE,) if way is Way.OBJECT else (),
                cost=cost,
                warnings=warnings,
                way=way,
            )
        # one document: the document that was counted is the document that
        # changes, a row that starts to match in between is never taken
        # instead, and a change by someone else gives matched 0; many:
        # the filter is run again, so a row that starts to match in between
        # is changed too (the count is a guard, not a transaction)
        find = (
            selecting if many else {"$and": [{"_id": {"$in": ids}}, selecting]}
        )

        async def run() -> WriterResult:
            outcome = await write(
                scoped_find(
                    svc.database, model, find, with_deleted=with_deleted
                )
            )
            # only a bulk writer queues a write and answers None, and no
            # bulk writer is set here
            return cast(WriterResult, outcome)

        outcome = await svc._journaled(
            action,
            collection,
            ids,
            {"filter": prepared, "many": many, "way": way.value, **detail},
            run,
            lambda o: (affected_by(o) or 0, None),
            partial=partial,
            many=many,
        )
        return WriteResult(
            operation,
            matched
            if outcome.matched_count is None
            else outcome.matched_count,
            affected_by(outcome) or 0,
            ids=ids,
            notes=notes,
            cost=cost,
            warnings=warnings,
            way=way,
        )

    # ---------------------------------------------------------- by object

    def _skipped(self, collection: str) -> SkipActionsOn | None:
        """What the model skips in a write by object: nothing where the
        person turned `run_hooks` on for the collection, else the hooks of
        the model (it still builds, validates and checks the revision)."""
        if collection in self._service.run_hooks:
            return None
        return SkipActionsOn.OWNER

    @staticmethod
    async def _as_object(
        model: type[Document],
        call: Callable[[HookErrorHandler], Awaitable[_T]],
    ) -> _T:
        """One call of the model on one object, its errors in the words of
        the access layer. The model is told to hand every error a hook of the
        application raises (of whatever kind) to `_hook_stopped` (the one
        place of the words of a hook error, for the panel and for MCP); a
        stale revision, or a row that was deleted meanwhile, says what to do;
        a value that no longer fits the model (the model does not validate on
        save) is a `StoredValueError`. Every other error (validation of the
        document, the driver failing the write itself) passes as it is."""

        def on_hook_error(stopped: Exception) -> BaseException:
            return Writes._hook_stopped(model, stopped)

        try:
            return await call(on_hook_error)
        except (RevisionConflictError, _ConditionNotMetError) as problem:
            raise RevisionChangedError(
                f"a document of '{model.__name__}' changed after it was "
                "read, so it was not written",
                hint="Read the document again and repeat the change.",
            ) from problem
        except DocumentNotFoundError as problem:
            # the row was deleted (or its write matched nothing) between the
            # load and the save: the same advice as a stale revision
            raise RevisionChangedError(
                f"a document of '{model.__name__}' was deleted or changed "
                "after it was read, so it was not written",
                hint="Read the document again and repeat the change.",
            ) from problem
        except StoredDataError as problem:
            # the row is written, and the value in it no longer fits the
            # model (the model does not validate on save)
            raise StoredValueError(
                f"a document of '{model.__name__}' was written, but the "
                f"stored value no longer fits the model: {problem.message}",
                hint="Write by query to put a value the model accepts, "
                "or change the value so that the model accepts it.",
            ) from problem

    @staticmethod
    def _hook_stopped(model: type[Document], stopped: Exception) -> HookError:
        """The error of a hook as a client may read it: only the kind of the
        error leaves here (the text of a hook is the application's own and
        may hold a secret); the error itself is the cause, and is logged."""
        logging.getLogger("beanie.platform.access").warning(
            "a hook of %s stopped a write by object",
            model.__name__,
            exc_info=stopped,
        )
        return HookError(
            f"a hook of '{model.__name__}' stopped the write "
            f"({type(stopped).__name__})",
            hint="The hook is code of the application and its message "
            "is not shown: change the request to what it accepts, or "
            "ask the owner of the application (the server log has "
            "the details).",
        )

    def _objects(
        self,
        write: Callable[[Document], Awaitable[int]],
    ) -> tuple[
        Callable[[FindMany[Any]], Awaitable[WriterResult]],
        Callable[[Exception], tuple[int, Sequence[Any]] | None],
    ]:
        """The write of a write by object and what it says when it breaks
        off: load the documents the guard counted, write each with the call
        of the model, one after the other (the caps bound the loop)."""
        policy = self._service.policy
        done: list[Any] = []
        written = 0

        async def run(query: FindMany[Any]) -> WriterResult:
            nonlocal written
            # the documents come from the database, never from the cache
            query = query.find(ignore_cache=True)
            if not policy.allow_unbounded_write:
                query = query.limit(policy.max_affected)
            try:
                rows = await query.to_list()
            except StoredDataError as problem:
                # a row that no longer fits the model cannot be loaded as an
                # object, so nothing was written (a write by query repairs it)
                raise AccessError(
                    f"nothing was changed: {problem.message}",
                    hint="Repair the stored value with a write by query "
                    "(way query, step update, $set), then repeat the "
                    "request.",
                ) from problem
            for item in rows:
                try:
                    written += await write(item)
                except StoredValueError:
                    # the row was written before the model refused to read it
                    written += 1
                    done.append(item.id)
                    raise
                done.append(item.id)
            return WriterResult(
                matched_count=len(done),
                modified_count=written,
                deleted_count=written,
            )

        return run, lambda _: (written, list(done))

    # --------------------------------------------------------------- insert

    async def insert(
        self,
        collection: str,
        documents: Sequence[Mapping[str, Any]],
        *,
        dry_run: bool = False,
    ) -> WriteResult:
        svc = self._service

        async def run() -> WriteResult:
            svc._require(collection, Right.CREATE)
            model = self._model(collection)
            if not documents:
                raise PolicyError(
                    "there is nothing to insert",
                    hint="Give at least one document.",
                )
            if len(documents) > svc.policy.max_affected:
                raise PolicyError(
                    f"at most {svc.policy.max_affected} documents can be "
                    f"inserted at once, got {len(documents)}",
                    hint="Insert in smaller batches.",
                )
            built = []
            for item in documents:
                data = from_ejson(dict(item))
                # a document of a class family is written as the class its
                # class id names (an unknown id is refused)
                own = self._class_of(collection, model, data)
                self._refuse_revision_in_insert(own, data)
                self._refuse_undeclared([own], [item])
                built.append(own.model_validate(convert_stored(own, data)))
            if any(item.is_deleted() for item in built):
                # a row born marked as deleted is a delete
                svc._require(collection, Right.DELETE)
            if dry_run:
                return WriteResult(
                    "insert",
                    len(built),
                    0,
                    dry_run=True,
                    notes=(PLAN_NOTE,),
                    way=Way.OBJECT,
                )

            skipped = self._skipped(collection)

            async def put() -> WriterResult:
                with Database(svc.database):
                    written = await self._as_object(
                        model,
                        lambda on_error: model.insert_many(
                            built,
                            skip_actions_on=skipped,
                            on_hook_error=on_error,
                        ),
                    )
                # None only when a bulk writer queued the insert
                return cast(WriterResult, written)

            outcome = await svc._journaled(
                "insert",
                collection,
                [],
                {
                    "documents": len(built),
                    "fields": _field_names(documents),
                    "way": Way.OBJECT.value,
                },
                put,
                lambda o: (
                    len(o.inserted_ids or ()),
                    list(o.inserted_ids or ()),
                ),
                partial=lambda problem: _bulk_written(problem, built),
            )
            ids = list(outcome.inserted_ids or ())
            return WriteResult(
                "insert",
                len(ids),
                len(ids),
                ids=ids,
                notes=(_object_note(skipped),),
                way=Way.OBJECT,
            )

        return await svc._audited(
            "insert",
            collection,
            {
                "documents": len(documents),
                "fields": _field_names(documents),
                "dry_run": dry_run,
                "way": Way.OBJECT.value,
            },
            run,
            lambda result: result.affected,
            lambda result: _ids_detail(result.ids),
        )

    # --------------------------------------------------------------- delete

    async def delete(
        self,
        collection: str,
        filter: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        hard: bool = False,
        way: Way = Way.QUERY,
    ) -> WriteResult:
        svc = self._service
        detail = {
            "filter": filter,
            "many": many,
            "expected_count": expected_count,
            "dry_run": dry_run,
            "hard": hard,
            "way": way.value,
        }
        soft = collection in svc.soft_delete and not hard

        async def run() -> WriteResult:
            svc._require(collection, Right.DELETE)
            model = self._model(collection)
            prepared, _ = svc._filter(collection, filter)
            selecting = await self._delete_scope(
                collection, model, prepared, hard=hard, way=way
            )
            skipped = self._skipped(collection)
            write, partial = self._objects(
                lambda item: self._delete_object(item, hard, skipped)
            )
            document = (
                None
                if many or dry_run
                else await self._stored_document(
                    model, selecting, with_deleted=hard
                )
            )
            return await self._write_rows(
                collection,
                model,
                prepared,
                selecting,
                operation="delete",
                action="hard_delete" if hard else "delete",
                many=many,
                expected_count=expected_count,
                dry_run=dry_run,
                with_deleted=hard,
                detail={"hard": hard}
                | ({} if document is None else {"document": document}),
                write=write
                if way is Way.OBJECT
                else lambda query: query.delete(hard=hard),
                affected_by=lambda outcome: outcome.deleted_count,
                way=way,
                partial=partial if way is Way.OBJECT else None,
                notes=(
                    (
                        "the documents are marked as deleted, not removed; "
                        "hard deletes them for good",
                    )
                    if soft
                    else ()
                )
                + (
                    _object_note(skipped)
                    if way is Way.OBJECT
                    else BY_QUERY_NOTE,
                ),
            )

        return await svc._audited(
            "delete",
            collection,
            detail,
            run,
            lambda r: r.affected,
            lambda r: _ids_detail(r.ids),
        )

    # -------------------------------------------------------------- restore

    async def restore(
        self,
        collection: str,
        filter: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        way: Way = Way.QUERY,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        """Bring back the rows a soft delete marked (the `restore` of the
        query of the model, or of each object)."""
        svc = self._service
        detail = {
            "filter": filter,
            "many": many,
            "expected_count": expected_count,
            "dry_run": dry_run,
            "way": way.value,
        }

        async def run() -> WriteResult:
            svc._require(collection, Right.DELETE)
            model = self._model(collection)
            if collection not in svc.soft_delete:
                raise PolicyError(
                    f"the model of '{collection}' has no soft delete, so "
                    "nothing in it can be restored",
                    hint="Set Settings.use_soft_delete = True on the model.",
                )
            prepared, _ = svc._filter(collection, filter)
            marked = {
                "$and": [
                    prepared,
                    {svc.soft_delete[collection]: {"$ne": None}},
                ]
            }
            skipped = self._skipped(collection)
            write, partial = self._objects(
                lambda item: self._restore_object(item, skipped)
            )
            return await self._write_rows(
                collection,
                model,
                prepared,
                marked,
                operation="restore",
                action="restore",
                many=many,
                expected_count=expected_count,
                dry_run=dry_run,
                with_deleted=True,
                detail=journal_detail or {},
                write=write
                if way is Way.OBJECT
                else lambda query: query.restore(),
                affected_by=lambda outcome: outcome.modified_count,
                way=way,
                partial=partial if way is Way.OBJECT else None,
                notes=(
                    _object_note(skipped)
                    if way is Way.OBJECT
                    else BY_QUERY_NOTE,
                ),
            )

        return await svc._audited(
            "restore",
            collection,
            detail,
            run,
            lambda r: r.affected,
            lambda r: _ids_detail(r.ids),
        )

    async def _delete_scope(
        self,
        collection: str,
        model: type[Document],
        prepared: Mapping[str, Any],
        *,
        hard: bool,
        way: Way,
    ) -> Mapping[str, Any]:
        """The filter a delete may write with, refusing one that would not do
        what it says. The classes of one family may disagree on soft delete.
        Without `hard`, a delete in a soft delete collection (the root's
        setting) never touches a class without soft delete, by query or by
        object; in any other collection a delete by query never touches a
        class with soft delete, and a delete by object marks its documents.
        A permanent delete of documents a soft delete only marks needs
        `allow_hard_delete`; without it they are never touched, even those
        that start to match after the check."""
        svc = self._service
        soft = collection in svc.soft_delete
        members = self._service._family(model)
        key = class_key_of(model)

        def ids(classes: list[type[Document]]) -> list[Any]:
            return [binding.family_of(m).class_id for m in classes]

        async def reaches(classes: list[type[Document]]) -> bool:
            if not classes:
                return False
            found = scoped_find(
                svc.database,
                model,
                {"$and": [prepared, {str(key): {"$in": ids(classes)}}]},
                with_deleted=hard,
                max_time_ms=svc.policy.max_time_ms,
                ignore_cache=True,
            )
            return await found.limit(1).count() > 0

        marking = [m for m in members if binding.has_soft_delete(m)]
        if hard:
            if not svc.policy.allow_hard_delete and (
                soft or await reaches(marking)
            ):
                what = (
                    "a soft delete collection"
                    if soft
                    else "documents a soft delete only marks"
                )
                raise PolicyError(
                    f"a hard delete of {what} is off on this server",
                    hint="Mark the rows as deleted (without hard), or "
                    "set allow_hard_delete in the policy.",
                )
            if svc.policy.allow_hard_delete or not marking:
                return prepared
            return {"$and": [prepared, {str(key): {"$nin": ids(marking)}}]}
        if way is Way.QUERY:
            odd = [m for m in members if binding.has_soft_delete(m) != soft]
        else:
            odd = [m for m in members if soft and m not in marking]
        if not odd:
            return prepared
        if await reaches(odd):
            names = ", ".join(m.__name__ for m in odd)
            raise PolicyError(
                f"the filter reaches documents of {names} in '{collection}': "
                + (
                    "that class has no soft delete, so they cannot be "
                    "marked as deleted"
                    if soft
                    else "a delete by query would remove them for good, "
                    "while their class only marks them"
                ),
                hint="Narrow the filter to leave them out, or delete them "
                "for good with hard: true (the policy must allow "
                "allow_hard_delete).",
            )
        return {"$and": [prepared, {str(key): {"$nin": ids(odd)}}]}

    async def _delete_object(
        self, item: Document, hard: bool, skipped: SkipActionsOn | None
    ) -> int:
        outcome = await self._as_object(
            type(item),
            lambda on_error: item.delete(
                hard=hard, skip_actions_on=skipped, on_hook_error=on_error
            ),
        )
        return (outcome.deleted_count or 0) if outcome is not None else 0

    async def _restore_object(
        self, item: Document, skipped: SkipActionsOn | None
    ) -> int:
        await self._as_object(
            type(item),
            lambda on_error: item.restore(
                skip_actions_on=skipped, on_hook_error=on_error
            ),
        )
        return 1

    # --------------------------------------------------------------- change

    @staticmethod
    def _stored_names(
        models: Sequence[type[Document]], values: Mapping[str, Any]
    ) -> dict[str, tuple[str, Any]]:
        """The fields of a change by the names the models give them (the
        first model that declares a field names it): stored key to
        (attribute, value). A key may be the attribute or the stored
        name."""
        fields: dict[str, Any] = {}
        for model in reversed(models):
            fields.update(model.model_fields)
        attributes: dict[str, str] = {"_id": "id"}
        for name, field in fields.items():
            attributes[name] = name
            attributes[field.alias or name] = name
        found: dict[str, tuple[str, Any]] = {}
        for key, value in values.items():
            attribute = attributes.get(key, key)
            declared = fields.get(attribute)
            found[(declared.alias or attribute) if declared else key] = (
                attribute,
                value,
            )
        return found

    @staticmethod
    def _refuse_unassignable(
        models: Sequence[type[Document]], attributes: Sequence[str]
    ) -> None:
        """A change assigns the fields a model declares and, for a model that
        keeps extra fields, names that are plain data: never a method or a
        property of the class, a private name, an operator or a path. A name
        that one of the models may take is allowed here; the model of each
        document is asked again when it is written."""
        for name in attributes:
            if not any(_assignable(model, name) for model in models):
                raise PolicyError(
                    f"'{name}' cannot be set: it is not a field of the model",
                    hint="Name a field the model declares, or an extra "
                    "field that is not a name of the model's own "
                    "(no method, no leading '_' or '$', no '.').",
                )

    async def _change_object(
        self,
        item: Document,
        assigned: Mapping[str, Any],
        guard: Mapping[str, Any],
        skipped: SkipActionsOn | None,
    ) -> int:
        """Apply `assigned` to `item` and persist only the changed fields
        atomically under `guard` (never upserting, never replacing untouched
        fields), running the model's validation and Save / SaveChanges hooks."""
        stateful = item.beanie_model.use_state_management
        keep_nulls = item.beanie_model.settings.keep_nulls
        before = (
            item.beanie_state._base.saved
            if stateful
            else encode_tree(item, keep_nulls)
        )
        for name, value in assigned.items():
            # validated and converted as the model says, whether or
            # not the class asks for validation on assignment
            item.__pydantic_validator__.validate_assignment(
                item,
                name,
                convert_stored(type(item), {name: value})[name],
            )
        if stateful and not item.beanie_state.is_changed:
            return 0
        event = EventTypes.SAVE_CHANGES if stateful else EventTypes.SAVE

        async def persist(on_error: HookErrorHandler) -> Document | None:
            with bound_to(item, self._service.database) as bound:
                call = WriteCall.of(
                    item,
                    event,
                    skip_actions=None,
                    skip_actions_on=skipped,
                    validates=True,
                    on_hook_error=on_error,
                )

                async def write(call: WriteCall) -> Document | None:
                    after = encode_tree(item, keep_nulls)
                    changes = before.changes(
                        after,
                        item._state_management_replace_objects(),
                        False,
                    )
                    removed = list(before.removed_keys(after))
                    if removed and changes:
                        # A dropped top-level key makes Snapshot.changes
                        # return every remaining top-level key; keep only
                        # keys whose value actually changed so unrelated
                        # concurrent edits are never clobbered.
                        keys = list(changes)
                        changed = {
                            keys[i] for i in before.differing(after, keys)
                        }
                        changes = {
                            k: v for k, v in changes.items() if k in changed
                        }
                    if not changes and not removed:
                        item.beanie_state._record()
                        return None
                    expressions: list[SetOperator | Unset] = []
                    if changes:
                        expressions.append(SetOperator(changes))
                    if removed:
                        expressions.append(Unset(dict.fromkeys(removed)))
                    return await update_row(
                        item,
                        *expressions,
                        ignore_revision=False,
                        with_deleted=False,
                        after=call.after,
                        database=bound,
                        only_if=guard,
                    )

                return await run_write(item, call, write)

        saved = await self._as_object(type(item), persist)
        return 1 if saved is not None else 0

    async def change(
        self,
        collection: str,
        filter: Mapping[str, Any],
        values: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        """Change fields of documents by object: load each document, assign
        the values and write only the changed fields atomically under the
        caller's guard filter (never upserting), so its hooks run, it
        validates as its own settings say and a stale revision or changed
        guarded field is refused."""
        svc = self._service
        detail = {
            "filter": filter,
            "update": {"$set": values},
            "many": many,
            "expected_count": expected_count,
            "dry_run": dry_run,
            "way": Way.OBJECT.value,
        }

        async def run() -> WriteResult:
            svc._require(collection, Right.EDIT)
            model = self._model(collection)
            if not isinstance(values, Mapping) or not values:
                raise PolicyError(
                    "there is nothing to change: give the fields and their "
                    "new values",
                    hint='For example {"status": "done"}.',
                )
            changes = from_ejson(dict(values))
            family = self._service._family(model)
            self._refuse_undeclared(family, [changes])
            named = self._stored_names(family, changes)
            stored = {key: value for key, (_, value) in named.items()}
            if "_id" in stored:
                raise PolicyError(
                    "the id of a document cannot be changed",
                    hint="Leave the id out of the fields.",
                )
            self._refuse_class_key_write(model, {"$set": stored})
            self._refuse_unassignable(
                family, [name for name, _ in named.values()]
            )
            self._refuse_revision_write(model, {"$set": stored})
            svc._keep_delete_mark_to_delete(collection, {"$set": stored})
            prepared, _ = svc._filter(collection, filter)
            assigned = {name: value for name, value in named.values()}
            # a field of one class is not a field of the others: every class
            # the filter reaches is asked before the first write, so a
            # refusal writes nothing (and a dry run refuses the same)
            for reached in await self._classes_reached(model, prepared):
                self._refuse_undeclared([reached], [changes])
                self._refuse_unassignable([reached], list(assigned))
            skipped = self._skipped(collection)

            async def assign(item: Document) -> int:
                return await self._change_object(
                    item, assigned, prepared, skipped
                )

            write, partial = self._objects(assign)
            result = await self._write_rows(
                collection,
                model,
                prepared,
                prepared,
                operation="change",
                action="change",
                many=many,
                expected_count=expected_count,
                dry_run=dry_run,
                with_deleted=False,
                detail={
                    "update": {"$set": stored},
                    **_change_detail({"$set": stored}),
                    **(journal_detail or {}),
                },
                write=write,
                affected_by=lambda outcome: outcome.modified_count,
                notes=(_object_note(skipped),),
                way=Way.OBJECT,
                partial=partial,
            )
            if (
                not result.dry_run
                and expected_count is not None
                and result.affected < expected_count
            ):
                raise RevisionChangedError(
                    f"{result.affected} of {expected_count} expected "
                    "documents were written: the others changed after they "
                    "were read, already hold these values, or the model does "
                    "not save the field (it is excluded from its dump)",
                    hint="Read the documents again and repeat the change "
                    "with values that differ from the stored ones.",
                )
            return result

        return await svc._audited(
            "change",
            collection,
            detail,
            run,
            lambda r: r.affected,
            lambda r: _ids_detail(r.ids),
        )

    # --------------------------------------------------------------- update

    async def update(
        self,
        collection: str,
        filter: Mapping[str, Any],
        update: Mapping[str, Any],
        *,
        many: bool = False,
        expected_count: int | None = None,
        dry_run: bool = False,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        svc = self._service
        detail = {
            "filter": filter,
            "update": update,
            "many": many,
            "expected_count": expected_count,
            "dry_run": dry_run,
        }

        async def run() -> WriteResult:
            svc._require(collection, Right.EDIT)
            if not isinstance(update, Mapping):
                raise PolicyError(
                    f"an update must be an object of operators, got "
                    f"{type(update).__name__}",
                    hint='For example {"$set": {"status": "done"}}.',
                )
            model = self._model(collection)
            changes = from_ejson(dict(update))
            prepared, _ = svc._filter(collection, filter)
            warnings = validate_update(
                changes,
                svc.policy,
                known_fields=svc._known_fields(collection),
            )
            self._refuse_revision_write(model, changes)
            self._refuse_class_key_write(model, changes)
            svc._keep_delete_mark_to_delete(collection, changes)
            return await self._write_rows(
                collection,
                model,
                prepared,
                prepared,
                operation="update",
                action="update",
                many=many,
                expected_count=expected_count,
                dry_run=dry_run,
                with_deleted=False,
                detail={
                    "update": changes,
                    **_change_detail(changes),
                    **(journal_detail or {}),
                },
                write=lambda query: query.update(changes),
                affected_by=lambda outcome: outcome.modified_count,
                notes=(BY_QUERY_NOTE,),
                warnings=warnings,
            )

        return await svc._audited(
            "update",
            collection,
            detail,
            run,
            lambda r: r.affected,
            lambda r: _ids_detail(r.ids),
        )

    def _refuse_sensitive_write(
        self, model: type[Document], changes: Mapping[str, Any]
    ) -> None:
        """Refuse bulk query updates that target any `Sensitive[T]` field on
        `model` or its class family."""
        sensitive: set[str] = set()
        for member in self._service._family(model):
            sensitive.update(hidden_paths(member))
        if not sensitive:
            return
        for path in _updated_paths(changes):
            for hidden in sensitive:
                if _overlap(path, hidden):
                    raise PolicyError(
                        f"cannot update sensitive field '{path}' in a query update",
                        hint="Sensitive fields are protected from bulk query "
                        "updates; remove the sensitive field from the update.",
                    )

    @staticmethod
    def _refuse_id_write(changes: Mapping[str, Any]) -> None:
        for path in _updated_paths(changes):
            if _overlap(path, "_id"):
                raise PolicyError(
                    "the id of a document cannot be changed",
                    hint="Leave '_id' out of the update.",
                )

    async def validated_update(
        self,
        collection: str,
        filter: Mapping[str, Any],
        update: Mapping[str, Any],
        *,
        many: bool = True,
        expected_count: int | None = None,
        dry_run: bool = False,
        sort: Mapping[str, Any] | Sequence[Any] | None = None,
        skip: int = 0,
        limit: int | None = None,
        journal_detail: Mapping[str, Any] | None = None,
    ) -> WriteResult:
        """Execute an MQL update inside a MongoDB transaction and validate
        every modified document against the collection's Beanie Document
        Pydantic model, rolling back the entire transaction if any document
        fails validation."""
        svc = self._service
        detail = {
            "filter": filter,
            "update": update,
            "many": many,
            "expected_count": expected_count,
            "dry_run": dry_run,
            "validated": True,
            **({"sort": sort} if sort else {}),
            **({"skip": skip} if skip else {}),
            **({"limit": limit} if limit is not None else {}),
        }

        async def run() -> WriteResult:
            svc._require(collection, Right.EDIT)
            if not isinstance(update, Mapping):
                raise PolicyError(
                    f"an update must be an object of operators, got "
                    f"{type(update).__name__}",
                    hint='For example {"$set": {"status": "done"}}.',
                )
            if isinstance(skip, bool) or not isinstance(skip, int) or skip < 0:
                raise PolicyError(
                    "skip must be a non-negative whole number",
                    hint="Use 0 or a positive integer.",
                )
            check_skip(svc.policy, skip)
            if limit is not None and (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or limit < 1
            ):
                raise PolicyError(
                    "limit must be a positive whole number",
                    hint="Use a positive integer such as 10, or leave limit blank to update all matching documents.",
                )
            order = _sort_spec(sort)
            model = self._model(collection)
            changes = from_ejson(dict(update))
            prepared, filter_warnings = svc._filter(collection, filter)
            empty_preview = dry_run and (
                not changes
                or all(
                    isinstance(body, Mapping) and not body
                    for body in changes.values()
                )
            )
            update_warnings: tuple[str, ...] = ()
            if not empty_preview:
                update_warnings = validate_update(
                    changes,
                    svc.policy,
                    known_fields=svc._known_fields(collection),
                )
                self._refuse_id_write(changes)
                self._refuse_sensitive_write(model, changes)
                self._refuse_revision_write(model, changes)
                self._refuse_class_key_write(model, changes)
                svc._keep_delete_mark_to_delete(collection, changes)
            warnings = (*filter_warnings, *update_warnings)

            if (
                not prepared
                and limit is None
                and not svc.policy.allow_unbounded_write
            ):
                raise PolicyError(
                    "an empty filter would change every document",
                    hint="Give a filter, set a limit, or have the policy "
                    "allow unbounded writes.",
                )

            counting = scoped_find(
                svc.database,
                model,
                prepared,
                with_deleted=False,
                max_time_ms=svc.policy.max_time_ms,
                ignore_cache=True,
            )
            cost = await write_cost(
                Database(svc.database),
                svc.policy,
                collection,
                model,
                counting,
                "update",
            )
            scoped_filter = counting.get_filter_query()
            raw_col = svc.database[collection]

            def target_cursor(session: Any = None) -> Any:
                cursor = raw_col.find(
                    scoped_filter,
                    {"_id": 1},
                    session=session,
                    max_time_ms=svc.policy.max_time_ms,
                )
                if order:
                    cursor = cursor.sort(order)
                if skip > 0:
                    cursor = cursor.skip(skip)
                if limit is not None:
                    cap = (
                        limit
                        if svc.policy.allow_unbounded_write
                        else min(limit, svc.policy.max_affected + 1)
                    )
                    cursor = cursor.limit(cap)
                elif not svc.policy.allow_unbounded_write:
                    cursor = cursor.limit(svc.policy.max_affected + 1)
                return cursor

            ids = [doc["_id"] async for doc in target_cursor()]
            if (
                not svc.policy.allow_unbounded_write
                and len(ids) > svc.policy.max_affected
            ):
                raise PolicyError(
                    f"the filter matches more than {svc.policy.max_affected} "
                    "documents, which is the most one write may change",
                    hint="Narrow the filter, or write in several steps.",
                )
            matched = len(ids)
            if expected_count is not None and matched != expected_count:
                raise ExpectedCountError(expected_count, matched)
            if not many and matched > 1:
                raise PolicyError(
                    f"the filter matches {matched} documents but only one is "
                    "to be changed",
                    hint="Narrow the filter (for example by _id), or set many "
                    "to change all of them.",
                )
            if dry_run or matched == 0:
                return WriteResult(
                    "update",
                    matched,
                    0,
                    dry_run=dry_run,
                    ids=ids,
                    cost=cost,
                    warnings=warnings,
                    way=Way.QUERY,
                )

            update_doc = RowGateway(model, svc.database).revised(changes)
            client = svc.database.client

            async def run_tx() -> WriterResult:
                try:
                    async with (
                        client.start_session() as session,
                        await session.start_transaction(),
                    ):
                        target_ids = [
                            doc["_id"]
                            async for doc in target_cursor(session=session)
                        ]
                        if (
                            not svc.policy.allow_unbounded_write
                            and len(target_ids) > svc.policy.max_affected
                        ):
                            raise PolicyError(
                                f"the filter matches more than "
                                f"{svc.policy.max_affected} documents, "
                                "which is the most one write may change",
                                hint="Narrow the filter, or write in "
                                "several steps.",
                            )
                        if not target_ids:
                            return WriterResult(
                                matched_count=0, modified_count=0
                            )
                        tx_filter = {"_id": {"$in": target_ids}}
                        res = await raw_col.update_many(
                            tx_filter, update_doc, session=session
                        )
                        async for raw_doc in raw_col.find(
                            tx_filter, session=session
                        ):
                            doc_id = raw_doc.get("_id")
                            try:
                                parse_obj(model, raw_doc, track=False)
                            except (
                                StoredDataError,
                                ValidationError,
                                UnknownClassValueError,
                            ) as exc:
                                msg = (
                                    exc.message
                                    if isinstance(exc, StoredDataError)
                                    else str(exc)
                                )
                                raise PolicyError(
                                    f"validation failed for document "
                                    f"_id={doc_id!r}: {msg}; all changes "
                                    "were rolled back",
                                    hint="Fix the update values so every "
                                    "matched document satisfies the "
                                    f"'{model.__name__}' model schema.",
                                ) from exc
                        return WriterResult(
                            matched_count=res.matched_count,
                            modified_count=res.modified_count,
                        )
                except OperationFailure as exc:
                    if exc.code == 20:
                        raise StateError(
                            "transactional model-validated updates require a "
                            "MongoDB replica set",
                            hint="Connect to a replica set (or single-node "
                            "replica set) to run transactional validated "
                            "updates.",
                        ) from exc
                    raise

            outcome = await svc._journaled(
                "update",
                collection,
                ids,
                {
                    "filter": prepared,
                    "many": many,
                    "way": Way.QUERY.value,
                    "validated": True,
                    "update": changes,
                    **_change_detail(changes),
                    **(journal_detail or {}),
                },
                run_tx,
                lambda o: (o.modified_count or 0, None),
                many=many,
            )
            return WriteResult(
                "update",
                matched
                if outcome.matched_count is None
                else outcome.matched_count,
                outcome.modified_count or 0,
                ids=ids,
                notes=(
                    "every modified document was validated against the model "
                    "inside a transaction",
                ),
                cost=cost,
                warnings=warnings,
                way=Way.QUERY,
            )

        return await svc._audited(
            "update",
            collection,
            detail,
            run,
            lambda r: r.affected,
            lambda r: _ids_detail(r.ids),
        )

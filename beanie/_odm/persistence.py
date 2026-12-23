from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NoReturn, cast

from bson import ObjectId
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from beanie._odm import binding
from beanie._odm.actions import (
    ActionDirections,
    AfterWrite,
    EventTypes,
    HookErrorHandler,
    run_hooks,
)
from beanie._odm.bulk import BulkWriter, WriterResult
from beanie._odm.cascade import (
    CascadeKind,
    apply_groups,
    build_plan,
    run_links,
)
from beanie._odm.fields import (
    BeanieObjectId,
    DeleteRules,
    WriteRules,
)
from beanie._odm.lifecycle import mark_client_id, settle
from beanie._odm.operators.find.comparison import id_filter
from beanie._odm.operators.update.general import Set as SetOperator
from beanie._odm.operators.update.general import Unset
from beanie._odm.queries.scope import (
    deleted_key_of,
    marked_error,
    row_is_marked,
)
from beanie._odm.queries.update import UpdateResponse
from beanie._odm.refresh import copy_keeping_links
from beanie._odm.revision import (
    RevisionChange,
    RevisionRule,
    revision_key_of,
    revision_rule,
)
from beanie._odm.row_gateway import RowGateway
from beanie._odm.stored_keys import DELETED_FIELD
from beanie._odm.utils.driver_errors import DRIVER_CALL_ERRORS, key_pattern_of
from beanie._odm.utils.encoder import Encoder
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.parsing import merge_models
from beanie._odm.utils.typing import extract_id_class, get_model_fields
from beanie.exceptions import (
    BeanieError,
    DocumentNotFoundError,
    MissingIdError,
    NotSupportedError,
    RevisionConflictError,
    UpdateError,
    UsageError,
)

if TYPE_CHECKING:
    from beanie.documents import Document


def _is_revision_clash(error: DuplicateKeyError, key: str) -> bool:
    """Whether a duplicate key error names the id or the revision (`key` is
    the stored name of the revision of the class)."""
    return bool({"_id", key} & key_pattern_of(error))


def _names_the_id(error: DuplicateKeyError) -> bool:
    """Whether a duplicate key error is about the `_id`."""
    return "_id" in key_pattern_of(error)


def _has_object_id_class(document: "Document") -> bool:
    id_class = extract_id_class(get_model_fields(document)["id"].annotation)
    return isinstance(id_class, type) and issubclass(id_class, ObjectId)


def refuse_missing_id(document: "Document") -> None:
    """A document whose id is not an ObjectId must have it before a write:
    the database would make an ObjectId, which another kind of id cannot hold."""
    if document.id is None and not _has_object_id_class(document):
        raise MissingIdError(
            f"a {type(document).__name__} without an id cannot be written: "
            "its id is not an ObjectId, so Beanie cannot make one",
            hint="Set the id before save() or insert(), for example "
            f"{type(document).__name__}(id=..., ...).",
        )


def assign_client_id(document: "Document") -> None:
    """Give a new document its id now, before it is written, when the id is
    an ObjectId (the database would make the same kind of value). A document
    that has an id keeps it; another kind of id comes from the caller, and a
    document without one is refused."""
    if document.id is not None:
        return
    refuse_missing_id(document)
    id_class = extract_id_class(get_model_fields(document)["id"].annotation)
    document.id = BeanieObjectId(id_class())
    mark_client_id(document)


def refuse_session_with_writer(
    session: AsyncClientSession | None, bulk_writer: BulkWriter | None
) -> None:
    """A call that is queued on a writer does not take a session: the session
    belongs to the writer. Refused before anything is queued."""
    if session is not None and bulk_writer is not None:
        raise NotSupportedError(
            "a session cannot be given together with bulk_writer: give it "
            "to the writer instead, BulkWriter(session=session)",
            hint="Give the session to the writer: BulkWriter(session=session).",
        )


async def insert_row(
    document: "Document",
    *,
    link_rule: WriteRules = WriteRules.DO_NOTHING,
    session: AsyncClientSession | None = None,
    skip_links: bool = False,
    database: AsyncDatabase | None = None,
    if_absent: bool,
    on_hook_error: HookErrorHandler | None = None,
) -> bool:
    """The write of one `insert`. With `if_absent` (a linked document of a
    cascade) a row with the `_id` of the document is left as it is; gives
    whether the document was inserted."""
    change = RevisionChange.of([document])
    change.apply()

    written = False
    try:
        plan = None
        if link_rule is WriteRules.WRITE:
            plan = await build_plan(
                document,
                CascadeKind.INSERT,
                skip_links,
                session=session,
                database=database,
                on_hook_error=on_hook_error,
            )
            await apply_groups(
                plan.before_groups,
                session,
                skip_links=skip_links,
                database=database,
                on_hook_error=on_hook_error,
            )

        payload = Encoder.dump(
            document,
            keep_nulls=document.beanie_model.settings.keep_nulls,
        )
        if if_absent:
            written = await RowGateway(
                type(document), database
            ).insert_if_absent(
                payload, session=session, document_id=document.id
            )
        else:
            await RowGateway(type(document), database).insert_one(
                payload, session=session, document_id=document.id
            )
            written = True
    finally:
        if not written:
            # a write that failed puts the old revision id back
            change.restore()

    if plan is not None:
        await apply_groups(
            plan.after_groups,
            session,
            skip_links=skip_links,
            database=database,
            on_hook_error=on_hook_error,
        )
    return written


async def replace_row(
    document: "Document",
    ignore_revision: bool = False,
    session: AsyncClientSession | None = None,
    bulk_writer: BulkWriter | None = None,
    link_rule: WriteRules = WriteRules.DO_NOTHING,
    skip_links: bool = False,
    with_deleted: bool = False,
    after: AfterWrite | None = None,
    database: AsyncDatabase | None = None,
    upsert: bool = False,
    on_hook_error: HookErrorHandler | None = None,
    **pymongo_kwargs: Any,
) -> "Document":
    """Write the whole document over its row. With `upsert` a missing row is
    inserted (what `save()` does); `pymongo_kwargs` go to the driver."""
    if document.id is None:
        raise with_place(
            MissingIdError(
                "Document must have an id",
                hint="Save the document first with insert() or save(), or load it from the database.",
            ),
            model=type(document),
            document_id=document.id,
        )

    refuse_session_with_writer(session, bulk_writer)

    plan = None
    if link_rule is WriteRules.WRITE:
        plan = await build_plan(
            document,
            CascadeKind.REPLACE,
            skip_links,
            on_hook_error=on_hook_error,
        )
        await apply_groups(
            plan.before_groups,
            session,
            ignore_revision,
            skip_links=skip_links,
            bulk_writer=bulk_writer,
            database=database,
            on_hook_error=on_hook_error,
        )

    # the new revision is made and set by replace_one;
    # this call only asks that the row still has the revision of this copy
    rule = revision_rule(document, check=not ignore_revision)
    find_query: dict[str, Any] = {
        **id_filter(f"{type(document).__name__}.replace()", document.id),
        **rule.where,
    }

    queued = bulk_writer is not None
    # the after-work of this write goes to the writer with the
    # operation
    if queued and after is not None:
        after.checks_revision = rule.checking
        if rule.checking:
            after.expected_revision = document.beanie_revision_id
    query = (
        document.find_one(find_query, with_deleted=with_deleted)
        ._in_database(database)
        ._evolve(_after_write=after if queued else None)
    )
    try:
        await query.replace_one(
            document,
            session=session,
            bulk_writer=bulk_writer,
            upsert=upsert,
            **pymongo_kwargs,
        )
    except DuplicateKeyError as error:
        await explain_duplicate(
            document,
            error,
            rule=rule,
            with_deleted=with_deleted,
            database=database,
        )
        raise with_place(error, document_id=document.id)
    except DRIVER_CALL_ERRORS as error:
        raise with_place(error, document_id=document.id)
    except DocumentNotFoundError as not_found:
        if queued:
            raise
        await explain_no_match(
            document,
            expected_revision=document.beanie_revision_id,
            checking_revision=rule.checking,
            with_deleted=with_deleted,
            session=session,
            cause=not_found,
            database=database,
        )

    if plan is not None:
        await apply_groups(
            plan.after_groups,
            session,
            ignore_revision,
            skip_links=skip_links,
            bulk_writer=bulk_writer,
            database=database,
            on_hook_error=on_hook_error,
        )
    return document


def revision_error(document: "Document") -> RevisionConflictError:
    name = type(document).__name__
    return RevisionConflictError(
        f"the {name} {document.id} was changed by someone else: its "
        "revision_id in the database is not the one of this copy",
        hint="Load the document again (get()), apply your change to the "
        "fresh copy and save it, or pass ignore_revision=True to write "
        "over the other change.",
    )


class _ConditionNotMetError(BeanieError):
    """The row is there, not marked, with the revision of this copy, and the
    extra condition of a conditional write (`Document._update_if`) is not
    true any more. Internal: `_update_if` turns it into `False`."""


async def explain_no_match(
    document: "Document",
    *,
    expected_revision: Any,
    checking_revision: bool,
    with_deleted: bool,
    session: AsyncClientSession | None,
    cause: BaseException | None = None,
    when_missing: Exception | None = None,
    conditional: bool = False,
    database: AsyncDatabase | None = None,
) -> NoReturn:
    """A write matched no row: read the row once and say why. The row is
    marked as deleted (and the write does not see marked rows), or its
    revision is not the one of this copy, or it is not there.

    :param cause: the error of the write that is being explained; a
        duplicate key error stays the error when nothing explains it
    :param when_missing: raised instead of "not found" when the row is
        not there (a clash on the revision index has no row of this id)
    :raises DocumentNotFoundError: the row is marked, is missing, or the write
        found nothing for another reason
    :raises RevisionConflictError: the row has another revision
    :raises _ConditionNotMetError: `conditional`, and nothing above explains the
        miss: the extra condition of the write is the reason
    """
    name = type(document).__name__
    row = await document.get_pymongo_collection(database).find_one(
        id_filter(name, document.id), session=session
    )
    error: Exception
    if row is None and when_missing is not None:
        error = when_missing
    elif row is None:
        who = f"the {name} {document.id}" if document.id else f"this {name}"
        error = DocumentNotFoundError(
            f"{who} is not in the collection",
            hint="It was deleted, or it was never saved: insert() it "
            "again, or use save(), which inserts a missing document.",
        )
    elif (
        binding.has_soft_delete(type(document))
        and not with_deleted
        and row_is_marked(row, deleted_key_of(type(document)))
    ):
        error = marked_error(document)
    elif (
        checking_revision
        and row.get(revision_key_of(document)) != expected_revision
    ):
        error = revision_error(document)
    elif isinstance(cause, DuplicateKeyError):
        error = cause
    elif conditional:
        raise _ConditionNotMetError from cause
    else:
        error = DocumentNotFoundError(
            f"the write of the {name} {document.id} matched no row",
            hint="The row changed while the write ran; read it again "
            "and repeat the write.",
        )
    with_place(error, model=type(document), document_id=document.id)
    if error is cause:
        raise error
    raise error from cause


async def explain_duplicate(
    document: "Document",
    error: DuplicateKeyError,
    *,
    rule: RevisionRule,
    with_deleted: bool,
    database: AsyncDatabase | None,
) -> None:
    """An upserting write found no row to write and tried to insert the `_id`
    of a row that is there: that row is marked as deleted, or has another
    revision. Say which (raises); any other duplicate key returns, and the
    caller raises it. The write failed, so inside a transaction the server
    has aborted it: the row is read outside the session."""
    key = revision_key_of(document)
    clash = rule.checking and _is_revision_clash(error, key)
    marked = (
        binding.has_soft_delete(type(document))
        and not with_deleted
        and document.id is not None
        and _names_the_id(error)
    )
    if clash or marked:
        await explain_no_match(
            document,
            expected_revision=rule.where.get(key),
            checking_revision=rule.checking,
            with_deleted=with_deleted,
            session=None,
            cause=error,
            when_missing=revision_error(document) if clash else error,
            database=database,
        )


async def save_row(
    document: "Document",
    session: AsyncClientSession | None = None,
    link_rule: WriteRules = WriteRules.DO_NOTHING,
    ignore_revision: bool = False,
    skip_links: bool = False,
    bulk_writer: BulkWriter | None = None,
    with_deleted: bool = False,
    after: AfterWrite | None = None,
    database: AsyncDatabase | None = None,
    on_hook_error: HookErrorHandler | None = None,
    **kwargs: Any,
) -> "Document":
    refuse_session_with_writer(session, bulk_writer)
    refuse_missing_id(document)
    if "upsert" in kwargs:
        raise UsageError(
            "upsert is not an option of save(): save() always upserts "
            "(inserts a new object, replaces a stored one).",
            hint="Remove upsert; save() already inserts a new object and replaces a stored one.",
        )

    plan = None
    if link_rule == WriteRules.WRITE:
        plan = await build_plan(
            document,
            CascadeKind.SAVE,
            skip_links,
            on_hook_error=on_hook_error,
        )
        await apply_groups(
            plan.before_groups,
            session,
            ignore_revision,
            skip_links=skip_links,
            bulk_writer=bulk_writer,
            database=database,
            on_hook_error=on_hook_error,
        )
    # The whole document replaces the row, so a key of the row that the
    # model does not declare goes too; upsert inserts a document that has
    # no row. save() runs the Save event, not the Replace event: the hooks
    # of the Save event were already run by the caller.
    assign_client_id(document)
    await replace_row(
        document,
        ignore_revision=ignore_revision,
        session=session,
        bulk_writer=bulk_writer,
        with_deleted=with_deleted,
        after=after,
        database=database,
        upsert=True,
        on_hook_error=on_hook_error,
        **kwargs,
    )
    if plan is not None:
        await apply_groups(
            plan.after_groups,
            session,
            ignore_revision,
            skip_links=skip_links,
            bulk_writer=bulk_writer,
            database=database,
            on_hook_error=on_hook_error,
        )
    return document


async def save_changes_row(
    document: "Document",
    ignore_revision: bool = False,
    session: AsyncClientSession | None = None,
    bulk_writer: BulkWriter | None = None,
    with_deleted: bool = False,
    after: AfterWrite | None = None,
    database: AsyncDatabase | None = None,
) -> "Document | None":
    # One encode answers both questions: is anything changed, and what.
    update = document.beanie_state._pending_update()
    if update is None:
        return None
    changes, removed = update
    if not changes and not removed:
        # the states differ but the update would be empty (a null that
        # is not stored): nothing to send, the state follows the document
        document.beanie_state._record()
        return None

    # A key that the document had and has no more is removed from the
    # row, whatever it held. A key lost inside a nested map goes with the
    # map, which is written whole.
    expressions: list[SetOperator | Unset] = []
    if changes:
        expressions.append(SetOperator(changes))
    if removed:
        expressions.append(Unset(dict.fromkeys(removed)))
    # save_changes() runs the SaveChanges event, not the Update event:
    # the write goes through update() with the Update
    # actions off.
    return await update_row(
        document,
        *expressions,
        ignore_revision=ignore_revision,
        session=session,
        bulk_writer=bulk_writer,
        with_deleted=with_deleted,
        after=after,
        database=database,
    )


async def insert_before_update(
    document: "Document",
    session: AsyncClientSession | None,
    bulk_writer: BulkWriter | None,
    skip_actions: list[ActionDirections | str] | None,
    database: AsyncDatabase | None = None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """Step one of `update(..., upsert=True)` on a document: insert the
    whole object unless its row is stored already. A row with the same
    `_id` that appears just before the insert is the same as a stored
    one: the step is skipped, not an error. Any other duplicate key
    (a unique index) is raised."""
    if bulk_writer is not None:
        raise UpdateError(
            "update(upsert=True) on a document runs in two steps (insert "
            "the object, then update it) and a bulk_writer cannot do "
            "that: it queues one operation without a read. Run it "
            "without the bulk_writer, or use save() for one upsert.",
            hint="Run update(upsert=True) without the bulk_writer, or use save().",
        )
    if document.id is not None:
        gateway = RowGateway(type(document), database)
        if await gateway.stored_row(document.id, session=session) is not None:
            return
    try:
        await document.insert(
            session=session,
            skip_actions=skip_actions,
            on_hook_error=on_hook_error,
        )
    except DuplicateKeyError as error:
        if not _names_the_id(error):
            raise


async def update_row(
    document: "Document",
    *args: dict[Any, Any] | Mapping[Any, Any],
    ignore_revision: bool = False,
    session: AsyncClientSession | None = None,
    bulk_writer: BulkWriter | None = None,
    update_hooks: list[ActionDirections | str] | None = None,
    with_deleted: bool = False,
    after: AfterWrite | None = None,
    database: AsyncDatabase | None = None,
    only_if: Mapping[str, Any] | None = None,
    on_hook_error: HookErrorHandler | None = None,
    **pymongo_kwargs: Any,
) -> "Document":
    """A plain command: the expressions of the caller
    are sent as they are, nothing of the state of the object is added.
    `update_hooks` is the skip choice of the Update actions, which run for
    their side effects only (what they change in the object is not
    written); None runs none: the write of `save()`, `save_changes()` and
    of the mark of a soft delete is not an Update event. The object is
    refreshed from the result.

    `only_if` is one more condition of the filter: when the
    row is there, not marked, with the revision of this copy, but the
    condition is false, `_ConditionNotMetError` is raised and nothing has
    been written."""
    settings = document.beanie_model.settings
    run_actions = update_hooks is not None
    skipped = list(update_hooks or [])

    expressions: list[Any] = list(args)
    revising = settings.use_revision
    rule = revision_rule(document, check=not ignore_revision)
    written_revision = rule.new
    if written_revision is not None:
        pipeline = next((e for e in expressions if isinstance(e, list)), None)
        if pipeline is None:
            expressions.append(
                SetOperator({revision_key_of(document): written_revision})
            )
        elif pipeline:
            # a pipeline takes the new revision as a stage of its own; an
            # empty one stays empty, so the query refuses it (a revision
            # stage must not make it look like a change)
            expressions[expressions.index(pipeline)] = [
                *pipeline,
                {"$set": {revision_key_of(document): written_revision}},
            ]
    # A document that has no id yet can only be inserted: a fresh id is
    # what the filter then looks for.
    where: dict[str, Any] = (
        {"_id": ObjectId()}
        if document.id is None
        else id_filter(f"{type(document).__name__}.update()", document.id)
    )
    if document.id is not None:
        where.update(rule.where)

    row_filter: dict[str, Any] = (
        {"$and": [where, dict(only_if)]} if only_if else where
    )

    if bulk_writer is not None and after is None:
        # a plain `update()` of a document on a writer has no call of
        # the ODM around it: its after-work is made here
        after = AfterWrite(document, None, [], on_hook_error=on_hook_error)

    def build(sent: list[Any]) -> Any:
        query = (
            document.find_one(row_filter, with_deleted=with_deleted)
            ._in_database(database)
            .update(
                *sent,
                session=session,
                bulk_writer=bulk_writer,
                response_type=(
                    None
                    if bulk_writer is not None
                    else UpdateResponse.NEW_DOCUMENT
                ),
                **pymongo_kwargs,
            )
        )
        # The saved state is taken from this document, not from the copy
        # that comes back: the copy is only read. A queued write takes
        # the after-work of the write of this document to the writer.
        return query._evolve(
            snapshot_result=False,
            _after_write=after,
            _revised=True,
        )

    queued = bulk_writer is not None
    work = after if queued else None
    if work is not None:
        work.checks_revision = rule.checking
        if rule.checking:
            work.expected_revision = document.beanie_revision_id
        # capture the baseline now (from the queued state, including any
        # soft-delete mark that this write applies) and install it when the
        # database has applied the write
        if work.mark is not None:
            previous_mark = getattr(document, DELETED_FIELD, None)
            document._set_deleted_at(work.mark[0])
            try:
                work.snapshot = document.beanie_state._capture()
            finally:
                document._set_deleted_at(previous_mark)
        else:
            work.snapshot = document.beanie_state._capture()
        work.revision = written_revision
        if run_actions:
            work.update_skipped = skipped
    # the query refuses a wrong expression when it is built, so the refusal
    # comes before any Update action runs (a revision class always has the
    # expression of its new revision: a call with no change is a touch)
    query = build(expressions)
    try:
        if run_actions:
            await run_hooks(
                document,
                EventTypes.UPDATE,
                ActionDirections.BEFORE,
                skipped,
                on_hook_error=on_hook_error,
            )
    except BaseException:
        # a hook that stops the write: the query is dropped on purpose, it is
        # not a forgotten await
        query._mark_awaited()
        raise
    try:
        stored = await query
    except DuplicateKeyError as error:
        await explain_duplicate(
            document,
            error,
            rule=rule,
            with_deleted=with_deleted,
            database=database,
        )
        raise with_place(error, document_id=document.id)

    if queued:
        return document

    if stored is None and not document._acknowledged(database):
        # w=0: the server says nothing, so no row comes back and a miss
        # cannot be told from a hit (no error)
        return document
    if stored is None:
        await explain_no_match(
            document,
            expected_revision=where.get(revision_key_of(document)),
            checking_revision=rule.checking,
            with_deleted=with_deleted,
            session=session,
            conditional=only_if is not None,
            database=database,
        )
    fresh = cast("Document", stored)
    copy_keeping_links(
        document,
        fresh,
        lambda: merge_models(
            document, fresh, allow_frozen=True, keep_excluded=True
        ),
    )
    document.id = fresh.id
    if revising:
        document.beanie_revision_id = fresh.beanie_revision_id

    document.beanie_state._record()
    settle(document)
    if run_actions:
        await run_hooks(
            document,
            EventTypes.UPDATE,
            ActionDirections.AFTER,
            skipped,
            on_hook_error=on_hook_error,
        )
    return document


async def delete_row(
    document: "Document",
    session: AsyncClientSession | None = None,
    bulk_writer: BulkWriter | None = None,
    link_rule: DeleteRules = DeleteRules.DO_NOTHING,
    skip_links: bool = False,
    hard: bool = False,
    after: AfterWrite | None = None,
    database: AsyncDatabase | None = None,
    on_hook_error: HookErrorHandler | None = None,
    **pymongo_kwargs: Any,
) -> WriterResult | None:
    refuse_session_with_writer(session, bulk_writer)

    if link_rule is DeleteRules.DELETE_LINKS:
        # `hard` goes down the links: a linked document of a soft delete
        # class is removed for good, marked ones too
        await run_links(
            document,
            CascadeKind.HARD_DELETE if hard else CascadeKind.DELETE,
            session,
            bulk_writer,
            skip_links,
            database,
            on_hook_error=on_hook_error,
        )

    # The row is removed for real, also when it is marked as deleted
    # already.
    return (
        await document.find_one(
            id_filter(f"{type(document).__name__}.delete()", document.id),
            with_deleted=binding.has_soft_delete(type(document)),
        )
        ._in_database(database)
        ._evolve(_after_write=after if bulk_writer is not None else None)
        .delete(
            session=session,
            bulk_writer=bulk_writer,
            hard=True,
            **pymongo_kwargs,
        )
    )

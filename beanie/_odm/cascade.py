"""The plan of a cascade: a write or a delete that also handles the loaded
documents linked to an object.

A cascade has two parts. The PLAN walks the links of the object in memory,
runs the before actions of every linked document once, and makes the ordered
list of steps. The APPLY runs the list.

The cascade of an insert never changes a stored linked document: the plan
reads whether a linked document with an id is stored. A stored one gets no
step and nothing below it is walked; an absent one is inserted by one server
operation that leaves a row stored in the meantime as it is. The plan of the
other cascades reads nothing from the database.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm import binding
from beanie._odm.actions import (
    ActionDirections,
    AfterSink,
    EventTypes,
    HookErrorHandler,
    SkipActionsOn,
    run_hooks,
)
from beanie._odm.database_context import bound_to
from beanie._odm.fields.link import (
    DeleteRules,
    RestoreRules,
    WriteRules,
    document_identity,
)
from beanie._odm.queries.scope import (
    deleted_key_of,
    marked_error,
    row_is_marked,
)
from beanie._odm.row_gateway import RowGateway
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.gather import gather_all
from beanie.exceptions import ModelError, NotSupportedError

if TYPE_CHECKING:
    from beanie._odm.bulk import BulkWriter
    from beanie.documents import Document


class StepAction(StrEnum):
    """What the owner does that starts a cascade, and what a step does to its
    document: one list for both."""

    INSERT = "INSERT"
    # a linked document of an insert that has an id and is not stored
    INSERT_IF_ABSENT = "INSERT_IF_ABSENT"
    SAVE = "SAVE"
    REPLACE = "REPLACE"
    DELETE = "DELETE"
    HARD_DELETE = "HARD_DELETE"
    RESTORE = "RESTORE"


# the operation of the owner that starts the cascade
CascadeKind = StepAction

_DELETE_KINDS = (CascadeKind.DELETE, CascadeKind.HARD_DELETE)
# every linked document comes before the owner: a delete and a restore
_LINKS_FIRST_KINDS = (*_DELETE_KINDS, CascadeKind.RESTORE)


# The events whose before actions run for a document, by what its step does.
_EVENTS: dict[StepAction, tuple[EventTypes, ...]] = {
    StepAction.INSERT: (EventTypes.INSERT,),
    StepAction.INSERT_IF_ABSENT: (EventTypes.INSERT,),
    StepAction.SAVE: (EventTypes.SAVE,),
    StepAction.REPLACE: (EventTypes.REPLACE,),
    StepAction.DELETE: (EventTypes.DELETE,),
    StepAction.HARD_DELETE: (EventTypes.DELETE,),
    # a restore runs its own event, as the soft delete runs Delete
    StepAction.RESTORE: (EventTypes.RESTORE,),
}

# the actions that put the whole document: the ones a validation comes before
_VALIDATED = (
    StepAction.INSERT,
    StepAction.INSERT_IF_ABSENT,
    StepAction.SAVE,
    StepAction.REPLACE,
)

_SKIP_ALL: list[ActionDirections | str] = [
    ActionDirections.BEFORE,
    ActionDirections.AFTER,
]


async def run_before(
    document: "Document",
    action: "StepAction",
    exclude: list[ActionDirections | str],
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """The before actions of `document` for what `action` does to it, once."""
    for event in _EVENTS[action]:
        await run_hooks(
            document,
            event,
            ActionDirections.BEFORE,
            exclude,
            on_hook_error=on_hook_error,
        )


async def run_after(
    document: "Document",
    action: "StepAction",
    exclude: list[ActionDirections | str],
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """The after actions of `document` for what `action` did to it."""
    for event in reversed(_EVENTS[action]):
        await run_hooks(
            document,
            event,
            ActionDirections.AFTER,
            exclude,
            on_hook_error=on_hook_error,
        )


@dataclass(frozen=True, eq=False)
class PlanStep:
    """One document of the cascade and what is done to it.

    `skip` marks a document that needs nothing and is not written: a linked
    document that a delete finds marked as deleted already (its links are
    walked), or one that an insert finds stored (its links are not).
    """

    document: "Document"
    action: StepAction
    depth: int = 0
    is_owner: bool = False
    skip: bool = False
    field_name: str | None = None
    in_list: bool = False


@dataclass(frozen=True, eq=False)
class PlanGroup:
    """The linked documents of ONE link field of one document. The items of
    a list of links are one group: without a session they are applied
    together."""

    field_name: str
    in_list: bool
    nodes: list["PlanNode"]


@dataclass(frozen=True, eq=False)
class PlanNode:
    """A document of the cascade with the groups that go before it and the
    groups that go after it."""

    step: PlanStep
    before: list[PlanGroup]
    after: list[PlanGroup]


def _flatten(groups: list[PlanGroup]) -> list[PlanStep]:
    steps: list[PlanStep] = []
    for group in groups:
        for node in group.nodes:
            steps.extend(_flatten_node(node))
    return steps


def _flatten_node(node: PlanNode) -> list[PlanStep]:
    return [*_flatten(node.before), node.step, *_flatten(node.after)]


@dataclass
class CascadePlan:
    """The plan of a cascade: the owner and the groups around it."""

    root: PlanNode

    @property
    def steps(self) -> list[PlanStep]:
        """Every step in the order of the plan, the owner among them."""
        return _flatten_node(self.root)

    @property
    def before_groups(self) -> list[PlanGroup]:
        """The groups that go before the owner."""
        return self.root.before

    @property
    def after_groups(self) -> list[PlanGroup]:
        """The groups that go after the owner (the back linked documents of
        a write cascade)."""
        return self.root.after

    @property
    def before_owner(self) -> list[PlanStep]:
        """The steps that go before the owner."""
        return _flatten(self.root.before)

    @property
    def after_owner(self) -> list[PlanStep]:
        """The steps that go after the owner."""
        return _flatten(self.root.after)


def _loaded_documents(value: Any, in_list: bool) -> list["Document"]:
    """The documents in a link field that are loaded (a reference that was
    not fetched, a None and an empty list give nothing)."""
    from beanie.documents import Document

    items = value if in_list and isinstance(value, list) else [value]
    return [item for item in items if isinstance(item, Document)]


def _action_for(
    document: "Document", kind: CascadeKind, is_owner: bool
) -> StepAction:
    if kind in _LINKS_FIRST_KINDS or is_owner:
        return kind
    if document.id is None:
        return StepAction.INSERT
    if kind is CascadeKind.INSERT:
        return StepAction.INSERT_IF_ABSENT
    return (
        StepAction.REPLACE if kind is CascadeKind.REPLACE else StepAction.SAVE
    )


async def _stored_row(
    document: "Document",
    database: AsyncDatabase | None,
    session: AsyncClientSession | None,
) -> Mapping[str, Any] | None:
    """The row of a linked document that an insert finds stored. A row that
    is marked as deleted cannot be linked: it is refused as a direct read or
    write of it is."""
    model = type(document)
    key = deleted_key_of(model) if binding.has_soft_delete(model) else None
    row = await RowGateway(model, database).stored_row(
        document.id, session=session, fields=() if key is None else (key,)
    )
    if row is None or key is None or not row_is_marked(row, key):
        return row
    error = marked_error(document)
    with_place(error, model=model, document_id=document.id)
    raise error


async def _make_step(
    document: "Document",
    kind: CascadeKind,
    depth: int,
    field_name: str,
    in_list: bool,
    skip_links: bool = False,
    *,
    session: AsyncClientSession | None = None,
    database: AsyncDatabase | None = None,
    on_hook_error: HookErrorHandler | None = None,
) -> PlanStep:
    """The step of a linked document. Its before actions run here, once
    (not at all when `skip_links`, and none for a document that an insert
    finds stored)."""
    action = _action_for(document, kind, is_owner=False)
    already_marked = (
        kind is CascadeKind.DELETE
        and binding.has_soft_delete(type(document))
        and document.is_deleted()
    )
    if kind is CascadeKind.RESTORE:
        # only a marked document of a class with soft delete is brought
        # back; its links are walked all the same
        already_marked = not (
            binding.has_soft_delete(type(document)) and document.is_deleted()
        )
    stored = False
    if action is StepAction.INSERT_IF_ABSENT:
        with bound_to(document, database, adopt_new=False) as bound:
            row = await _stored_row(document, bound, session)
        stored = row is not None
        settings = binding.settings_of(type(document))
        if not stored and settings is not None and settings.timeseries:
            raise NotSupportedError(
                f"{type(document).__name__}: a linked time-series document "
                "with an id that is not stored cannot be inserted by a "
                "cascade, its collection has no unique id",
                hint="Leave its id unset, or insert() it before the owner.",
            )
    skip = already_marked or stored
    if not skip:
        exclude = list(_SKIP_ALL) if skip_links else []
        if action in _VALIDATED:
            # a linked document is validated as a direct write validates it:
            # the validation and its hooks first, then the before hooks of
            # its event (the write does not validate it again)
            await document.validate_self(
                skip_actions=exclude, on_hook_error=on_hook_error
            )
        await run_before(
            document, action, exclude, on_hook_error=on_hook_error
        )
    return PlanStep(
        document=document,
        action=action,
        depth=depth,
        skip=skip,
        field_name=field_name,
        in_list=in_list,
    )


async def _subtree(
    document: "Document",
    step: PlanStep,
    kind: CascadeKind,
    seen: set[tuple[Any, ...]],
    skip_links: bool = False,
    *,
    session: AsyncClientSession | None = None,
    database: AsyncDatabase | None = None,
    on_hook_error: HookErrorHandler | None = None,
) -> PlanNode:
    """The node of `document` with everything below it."""
    forward: list[PlanGroup] = []
    back: list[PlanGroup] = []
    in_field_order: list[PlanGroup] = []
    for name, info in (document.beanie_links.fields or {}).items():
        in_list = info.link_type.is_list
        nodes: list[PlanNode] = []
        for linked in _loaded_documents(getattr(document, name), in_list):
            identity = document_identity(linked)
            if identity in seen:
                continue
            seen.add(identity)
            child = await _make_step(
                linked,
                kind,
                step.depth + 1,
                name,
                in_list,
                skip_links,
                session=session,
                database=database,
                on_hook_error=on_hook_error,
            )
            if child.skip and kind is CascadeKind.INSERT:
                # stored: what hangs below it would be linked by nothing
                nodes.append(PlanNode(step=child, before=[], after=[]))
                continue
            nodes.append(
                await _subtree(
                    linked,
                    child,
                    kind,
                    seen,
                    skip_links,
                    session=session,
                    database=database,
                    on_hook_error=on_hook_error,
                )
            )
        if not nodes:
            continue
        group = PlanGroup(field_name=name, in_list=in_list, nodes=nodes)
        in_field_order.append(group)
        (back if info.link_type.is_back else forward).append(group)
    if kind in _LINKS_FIRST_KINDS:
        return PlanNode(step=step, before=in_field_order, after=[])
    return PlanNode(step=step, before=forward, after=back)


async def build_plan(
    owner: "Document",
    kind: CascadeKind,
    skip_links: bool = False,
    *,
    session: AsyncClientSession | None = None,
    database: AsyncDatabase | None = None,
    on_hook_error: HookErrorHandler | None = None,
) -> CascadePlan:
    """Walk the loaded links of `owner` and make the plan.

    A write cascade: the forward linked documents, the owner, the back linked
    documents. A delete cascade: every linked document, then the owner. A
    document that is on the way already is not taken again, so a cycle ends.
    The before actions of the linked documents run here, once each; the
    owner runs its own. Nothing is written; only an insert reads (with
    `session`, in `database`) which linked documents are stored.
    """
    owner_step = PlanStep(
        document=owner,
        action=_action_for(owner, kind, is_owner=True),
        is_owner=True,
    )
    seen = {document_identity(owner)}
    return CascadePlan(
        root=await _subtree(
            owner,
            owner_step,
            kind,
            seen,
            skip_links,
            session=session,
            database=database,
            on_hook_error=on_hook_error,
        )
    )


async def run_links(
    owner: "Document",
    kind: CascadeKind,
    session: AsyncClientSession | None,
    bulk_writer: "BulkWriter | None",
    skip_links: bool,
    database: AsyncDatabase | None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """The links of a delete or a restore cascade, inside the write of the
    owner: the before hooks of the linked documents, their own methods with
    their own hooks. The one place for hard delete, soft delete and restore
    (the write cascades build their plan and apply it themselves)."""
    plan = await build_plan(
        owner, kind, skip_links, on_hook_error=on_hook_error
    )
    await apply_groups(
        plan.before_groups,
        session,
        skip_links=skip_links,
        bulk_writer=bulk_writer,
        database=database,
        on_hook_error=on_hook_error,
    )


@dataclass
class ManyPlan:
    """The plan of `insert_many`: the groups that go before the owners, the
    owners, and the groups that go after them (back linked documents)."""

    before_groups: list[PlanGroup]
    owners: Sequence["Document"]
    after_groups: list[PlanGroup]


async def build_many_plan(
    owners: Sequence["Document"],
    *,
    cascade: bool,
    owner_exclude: list[ActionDirections | str],
    skip_links: bool = False,
    session: AsyncClientSession | None = None,
    database: AsyncDatabase | None = None,
    on_hook_error: HookErrorHandler | None = None,
) -> ManyPlan:
    """
    One plan over all `owners`: the before actions of every owner run in it,
    and with `cascade` the linked documents of all owners are walked into
    ONE list, a document that two owners link once. Nothing is written.
    """
    seen = {document_identity(owner) for owner in owners}
    before: list[PlanGroup] = []
    after: list[PlanGroup] = []
    for owner in owners:
        await run_before(
            owner,
            StepAction.INSERT,
            owner_exclude,
            on_hook_error=on_hook_error,
        )
        if not cascade:
            continue
        step = PlanStep(
            document=owner, action=StepAction.INSERT, is_owner=True
        )
        node = await _subtree(
            owner,
            step,
            CascadeKind.INSERT,
            seen,
            skip_links,
            session=session,
            database=database,
            on_hook_error=on_hook_error,
        )
        before.extend(node.before)
        after.extend(node.after)
    return ManyPlan(before_groups=before, owners=owners, after_groups=after)


async def _apply_step(
    step: PlanStep,
    session: AsyncClientSession | None,
    ignore_revision: bool,
    skip_links: bool = False,
    bulk_writer: "BulkWriter | None" = None,
    database: AsyncDatabase | None = None,
    after_sink: AfterSink | None = None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    if bulk_writer is not None:
        await _queue_step(
            step,
            bulk_writer,
            ignore_revision,
            skip_links,
            database,
            on_hook_error=on_hook_error,
        )
        return
    await _run_step(
        step,
        session,
        None,
        ignore_revision,
        skip_links,
        database,
        after_sink,
        on_hook_error=on_hook_error,
    )


async def _run_step(
    step: PlanStep,
    session: AsyncClientSession | None,
    bulk_writer: "BulkWriter | None",
    ignore_revision: bool,
    skip_links: bool,
    database: AsyncDatabase | None = None,
    after_sink: AfterSink | None = None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """Do what one step says to its document: write it now (`session`), or
    put the operation on `bulk_writer`. An action that is not listed is an
    error, never a delete."""
    document = step.document
    # `session` and `bulk_writer` are never both given: the writer has the
    # session of its own
    # the plan ran the before hooks of the linked document: the write does
    # not run them again; a cascade that skips the actions of links skips all
    skip_on = SkipActionsOn.OWNER_AND_LINKS if skip_links else None
    match step.action:
        case StepAction.INSERT | StepAction.INSERT_IF_ABSENT:
            if_absent = step.action is StepAction.INSERT_IF_ABSENT
            if bulk_writer is not None:
                await document._queue_insert(
                    bulk_writer,
                    skip_actions_on=skip_on,
                    before_done=True,
                    database=database,
                    if_absent=if_absent,
                    on_hook_error=on_hook_error,
                )
            else:
                await document._insert_run(
                    database=database,
                    link_rule=WriteRules.DO_NOTHING,
                    session=session,
                    skip_actions=None,
                    skip_actions_on=skip_on,
                    before_done=True,
                    after_sink=after_sink,
                    if_absent=if_absent,
                    on_hook_error=on_hook_error,
                )
        case StepAction.SAVE:
            await document._save_run(
                database=database,
                pymongo_kwargs={},
                session=session,
                bulk_writer=bulk_writer,
                ignore_revision=ignore_revision,
                skip_actions=None,
                skip_actions_on=skip_on,
                link_rule=WriteRules.DO_NOTHING,
                with_deleted=False,
                before_done=True,
                after_sink=after_sink,
                on_hook_error=on_hook_error,
            )
        case StepAction.REPLACE:
            await document._replace_run(
                database=database,
                pymongo_kwargs={},
                session=session,
                bulk_writer=bulk_writer,
                ignore_revision=ignore_revision,
                skip_actions=None,
                skip_actions_on=skip_on,
                link_rule=WriteRules.DO_NOTHING,
                with_deleted=False,
                before_done=True,
                after_sink=after_sink,
                on_hook_error=on_hook_error,
            )
        case StepAction.RESTORE:
            await document._restore_run(
                database=database,
                link_rule=RestoreRules.DO_NOTHING,
                skip_actions=None,
                skip_actions_on=skip_on,
                before_done=True,
                after_sink=after_sink,
                pymongo_kwargs={},
                session=session,
                bulk_writer=bulk_writer,
                on_hook_error=on_hook_error,
            )
        case StepAction.HARD_DELETE | StepAction.DELETE:
            await document._delete_run(
                database=database,
                link_rule=DeleteRules.DO_NOTHING,
                skip_actions=None,
                skip_actions_on=skip_on,
                hard=step.action is StepAction.HARD_DELETE,
                before_done=True,
                after_sink=after_sink,
                pymongo_kwargs={},
                session=session,
                bulk_writer=bulk_writer,
                on_hook_error=on_hook_error,
            )
        case _:
            raise ModelError(
                f"{type(document).__name__}: the cascade has no action "
                f"{step.action!r} for a linked document",
                hint="This is a bug in Beanie: report it.",
            )


async def _queue_step(
    step: PlanStep,
    bulk_writer: "BulkWriter",
    ignore_revision: bool,
    skip_links: bool,
    database: AsyncDatabase | None = None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """Put the operation of one linked document on the writer. Nothing is
    sent; the actions after it and its saved state are done now."""
    document = step.document
    # the key holds the action: another owner that wants the same action on
    # the same unchanged linked document is satisfied, a different action (a
    # delete after a save) or a later edit is queued too, in call order. An
    # insert and a save of one new document are the same write. An insert of
    # an absent document adds nothing after a queued save of it, whatever
    # that one holds; a save queued after the insert is not dropped.
    action = (
        StepAction.SAVE if step.action is StepAction.INSERT else step.action
    )
    # repeats of the insert of an absent document are equal by their filter
    covered_by = (
        (StepAction.SAVE,)
        if step.action is StepAction.INSERT_IF_ABSENT
        else ()
    )
    start = len(bulk_writer._entries)
    await _run_step(
        step,
        None,
        bulk_writer,
        ignore_revision,
        skip_links,
        database,
        on_hook_error=on_hook_error,
    )
    # after the operation: an insert gave the document its id
    bulk_writer._cascade_record(
        document_identity(document), action, start, covered_by=covered_by
    )


async def _apply_node(
    node: PlanNode,
    session: AsyncClientSession | None,
    ignore_revision: bool,
    skip_links: bool = False,
    bulk_writer: "BulkWriter | None" = None,
    database: AsyncDatabase | None = None,
    after_sink: AfterSink | None = None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    await apply_groups(
        node.before,
        session,
        ignore_revision,
        skip_links,
        bulk_writer,
        database=database,
        after_sink=after_sink,
        on_hook_error=on_hook_error,
    )
    if not node.step.skip and not node.step.is_owner:
        await _apply_step(
            node.step,
            session,
            ignore_revision,
            skip_links,
            bulk_writer,
            database,
            after_sink,
            on_hook_error=on_hook_error,
        )
    await apply_groups(
        node.after,
        session,
        ignore_revision,
        skip_links,
        bulk_writer,
        database=database,
        after_sink=after_sink,
        on_hook_error=on_hook_error,
    )


async def _apply_together(
    nodes: list[PlanNode],
    ignore_revision: bool,
    skip_links: bool,
    database: AsyncDatabase | None,
    after_sink: AfterSink | None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """The items of one list of links, their database work together (no
    session, no writer). The after hooks of every item wait in a sink of its
    own and run here, in the order of the list, when all of them are done
    (or go to `after_sink` when this list is inside another one that does the
    same). All of them are finished before an error is raised (the first one,
    the others are notes on it)."""
    sinks: list[AfterSink] = [[] for _ in nodes]
    pending = gather_all(
        [
            _apply_node(
                node,
                None,
                ignore_revision,
                skip_links,
                None,
                database,
                sink,
                on_hook_error=on_hook_error,
            )
            for node, sink in zip(nodes, sinks, strict=True)
        ]
    )
    errors: list[Exception] = []
    try:
        await pending
    except Exception as error:
        errors.append(error)
    for run in (run for sink in sinks for run in sink):
        if after_sink is not None:
            after_sink.append(run)
            continue
        try:
            await run()
        except Exception as error:
            errors.append(error)
    if errors:
        first = errors[0]
        for other in errors[1:]:
            first.add_note(f"{type(other).__name__}: {other!r}")
        raise first


async def apply_groups(
    groups: list[PlanGroup],
    session: AsyncClientSession | None = None,
    ignore_revision: bool = False,
    skip_links: bool = False,
    bulk_writer: "BulkWriter | None" = None,
    database: AsyncDatabase | None = None,
    after_sink: AfterSink | None = None,
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """Run the groups one after another. The before actions ran in
    the plan, so they are not run again.

    With a `bulk_writer` the operations are put on the writer, strictly in
    the order of the plan, and nothing is sent; the session is the writer's.

    With a session the documents are applied strictly one after another, in
    the order of the plan, and the first failure stops the rest. Without a
    session the database work of the items of one list of links runs
    together, and their after actions run afterwards in the order of the
    list, the same every time.
    """
    for group in groups:
        if (
            session is None
            and bulk_writer is None
            and group.in_list
            and len(group.nodes) > 1
        ):
            await _apply_together(
                group.nodes,
                ignore_revision,
                skip_links,
                database,
                after_sink,
                on_hook_error=on_hook_error,
            )
            continue
        for node in group.nodes:
            await _apply_node(
                node,
                session,
                ignore_revision,
                skip_links,
                bulk_writer,
                database,
                after_sink,
                on_hook_error=on_hook_error,
            )


__all__ = [
    "CascadeKind",
    "CascadePlan",
    "ManyPlan",
    "PlanGroup",
    "PlanNode",
    "run_links",
    "PlanStep",
    "StepAction",
    "apply_groups",
    "build_many_plan",
    "build_plan",
    "run_after",
    "run_before",
]

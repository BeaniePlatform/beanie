"""One owner for the steps of a write of a document.

A public write method builds a `WriteCall` once (what the caller asked: the
event, the skip choice, the bulk writer) and hands it to `run_write` with the
body that does the real work. `run_write` runs the steps in one fixed order:

    id, validation, files bound, before hooks (not when `before_done`),
    body, baseline,
    then for a direct write: files settled, after hooks;
    for a write queued on a writer: the `AfterWrite` of the call waits until
    the writer applies the operation (the body hands it to the writer).
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from inspect import isawaitable
from typing import TYPE_CHECKING, Any, Final, TypeVar, overload

from beanie._odm.actions import (
    ActionDirections,
    ActionRegistry,
    After,
    AfterSink,
    AfterWrite,
    Before,
    EventTypes,
    HookErrorHandler,
    SkipActionsOn,
    _settle_files,
    check_on_hook_error,
    check_skip_names,
    resolve_skip,
    run_hooks,
)
from beanie._odm.fields.stored_file import bind_files, file_fields
from beanie._odm.lifecycle import mark_queued, settle
from beanie._odm.persistence import assign_client_id

if TYPE_CHECKING:
    from pymongo.asynchronous.client_session import AsyncClientSession

    from beanie._odm.bulk import BulkWriter
    from beanie.documents import Document

R = TypeVar("R")

# what the body of a write gives when the database kept the row it had: the
# document is not stored by this call, so it gets no baseline and no after
# hooks
NOT_WRITTEN: Final = object()


@dataclass(frozen=True, eq=False)
class WriteCall:
    """What a caller asked of one write, built once by the public method.

    `skipped` is the skip choice resolved (a wrong choice is refused when the
    call is built, before the id is given and before any hook runs). `after`
    is the work that follows the write; it is the same object for the whole
    call and it is mutable: the body fills it in and, for a queued write,
    hands it to the writer.
    """

    event: EventTypes
    skipped: list[ActionDirections | str]
    skip_links: bool
    skip_actions: list[ActionDirections | str] | None
    skip_actions_on: SkipActionsOn | None
    writer: "BulkWriter | None"
    after: AfterWrite
    session: "AsyncClientSession | None" = None
    gives_id: bool = False
    validates: bool = False
    takes_baseline: bool = False
    keeps_files: bool = False
    binds_files: bool = True
    before_done: bool = False
    # the after hooks wait here (for the caller to run them in an order of
    # its own) instead of running at once; None runs them at once
    after_sink: AfterSink | None = None
    on_hook_error: HookErrorHandler | None = None

    @classmethod
    def of(
        cls,
        document: "Document",
        event: EventTypes,
        *,
        skip_actions: list[ActionDirections | str] | None,
        skip_actions_on: SkipActionsOn | None,
        session: "AsyncClientSession | None" = None,
        writer: "BulkWriter | None" = None,
        gives_id: bool = False,
        validates: bool = False,
        takes_baseline: bool = False,
        keeps_files: bool = False,
        binds_files: bool = True,
        before_done: bool = False,
        after_sink: AfterSink | None = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> "WriteCall":
        check_on_hook_error(on_hook_error)
        skipped, skip_links = resolve_skip(skip_actions, skip_actions_on)
        check_skip_names(type(document), skip_actions)
        active_session = (
            session
            if session is not None
            else (writer.session if writer is not None else None)
        )
        return cls(
            event=event,
            skipped=skipped,
            skip_links=skip_links,
            skip_actions=skip_actions,
            skip_actions_on=skip_actions_on,
            writer=writer,
            after=AfterWrite(
                document,
                event,
                skipped,
                not keeps_files,
                session=active_session,
                on_hook_error=on_hook_error,
            ),
            session=active_session,
            gives_id=gives_id,
            validates=validates,
            takes_baseline=takes_baseline,
            keeps_files=keeps_files,
            binds_files=binds_files,
            before_done=before_done,
            after_sink=after_sink,
            on_hook_error=on_hook_error,
        )


@overload
async def run_write(
    document: "Document",
    call: WriteCall,
    body: Callable[[WriteCall], Awaitable[R]],
) -> R: ...


@overload
async def run_write(
    document: "Document",
    call: WriteCall,
    body: Callable[[WriteCall], None],
) -> None: ...


async def run_write(
    document: "Document",
    call: WriteCall,
    body: Callable[[WriteCall], Any],
) -> Any:
    """Run `body` (a coroutine function, or a plain function that has
    nothing to await) with the steps of a write around it, in the fixed
    order."""
    if call.gives_id:
        assign_client_id(document)
    if call.validates and not call.before_done:
        skip: dict[str, Any] = {}
        if call.skip_actions is not None:
            skip["skip_actions"] = call.skip_actions
        if call.skip_actions_on is not None:
            skip["skip_actions_on"] = call.skip_actions_on
        await document.validate_self(**skip, on_hook_error=call.on_hook_error)
    with_files = call.binds_files and bool(file_fields(type(document)))
    if with_files:
        bind_files(document)
    if not call.before_done:
        await run_hooks(
            document,
            call.event,
            Before,
            call.skipped,
            on_hook_error=call.on_hook_error,
        )
    queued = call.writer is not None
    outcome = body(call)
    result = await outcome if isawaitable(outcome) else outcome
    if result is NOT_WRITTEN:
        return None
    if queued:
        if call.after.taken:
            mark_queued(document)
    elif call.event is not EventTypes.VALIDATE_ON_SAVE:
        if not (
            call.event is EventTypes.DELETE
            and getattr(result, "deleted_count", None) == 0
        ):
            settle(
                document,
                call.event is EventTypes.DELETE and call.after.removes_row,
            )
    if call.takes_baseline:
        if queued:
            # the baseline is captured from the queued state and installed
            # when the database has applied the write
            call.after.snapshot = document.beanie_state._capture()
        else:
            document.beanie_state._record()
    if not queued:
        if with_files:
            await _settle_files(
                document,
                call.event,
                not call.keeps_files,
                session=call.session,
            )
        if call.after_sink is None:
            await run_hooks(
                document,
                call.event,
                After,
                call.skipped,
                on_hook_error=call.on_hook_error,
            )
        else:
            event, skipped, on_hook_error = (
                call.event,
                call.skipped,
                call.on_hook_error,
            )
            call.after_sink.append(
                lambda: run_hooks(
                    document,
                    event,
                    After,
                    skipped,
                    on_hook_error=on_hook_error,
                )
            )
    elif not call.after.taken:
        # nothing was queued, so there is nothing to wait for
        await call.after.run()
    return result


async def validate_many(
    documents: "Sequence[Document]",
    *,
    skip_actions: list[ActionDirections | str] | None,
    skip_actions_on: SkipActionsOn | None,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """Validate every document in a batch before any before hook runs or
    anything is written. A bad document stops the call here."""
    skip: dict[str, Any] = {}
    if skip_actions is not None:
        skip["skip_actions"] = skip_actions
    if skip_actions_on is not None:
        skip["skip_actions_on"] = skip_actions_on
    for document in documents:
        # a class that neither validates nor has a validation hook pays
        # nothing per object
        if document.beanie_model.settings.validate_on_save or any(
            ActionRegistry.get_action_list(
                type(document), EventTypes.VALIDATE_ON_SAVE, direction
            )
            for direction in (Before, After)
        ):
            await document.validate_self(**skip, on_hook_error=on_hook_error)


async def prepare_many(
    documents: "Sequence[Document]",
    *,
    skip_actions: list[ActionDirections | str] | None,
    skip_actions_on: SkipActionsOn | None,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """The first steps of a write for a list of documents: the id of each one,
    then the validation of each one, all of them before any before hook runs
    or anything is written. A bad document stops the call here."""
    for document in documents:
        assign_client_id(document)
    await validate_many(
        documents,
        skip_actions=skip_actions,
        skip_actions_on=skip_actions_on,
        on_hook_error=on_hook_error,
    )

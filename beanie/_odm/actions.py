"""Hooks of a document: the events and directions, the registry that keeps the
hooks of every document class, the decorators that mark a hook, and the work
that follows a write (`AfterWrite`).

A hook is marked with `before_event`, `after_event` or `before_field_change`.
The marks only describe the hook: the initializer of a document class reads
them and registers the function in `ActionRegistry`. `run_write`
(`beanie._odm.write_call`) runs the registered hooks around a write.
"""

import inspect
import weakref
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
)
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar
from uuid import UUID

from beanie._odm.fields.stored_file import (
    file_fields,
    flush_stale,
    release_files,
)
from beanie._odm.utils.gather import gather_all
from beanie.exceptions import ModelError, QueryError

if TYPE_CHECKING:
    from pymongo.asynchronous.client_session import AsyncClientSession

    from beanie.documents import Document


class EventTypes(StrEnum):
    INSERT = "INSERT"
    REPLACE = "REPLACE"
    SAVE = "SAVE"
    SAVE_CHANGES = "SAVE_CHANGES"
    VALIDATE_ON_SAVE = "VALIDATE_ON_SAVE"
    DELETE = "DELETE"
    UPDATE = "UPDATE"
    RESTORE = "RESTORE"


class ActionDirections(StrEnum):
    BEFORE = "BEFORE"
    AFTER = "AFTER"


class SkipActionsOn(StrEnum):
    """What `skip_actions_on` of a write can skip: `OWNER` the actions of the
    document itself, `OWNER_AND_LINKS` those of the linked documents too."""

    OWNER = "OWNER"
    OWNER_AND_LINKS = "OWNER_AND_LINKS"


Insert = EventTypes.INSERT
Replace = EventTypes.REPLACE
Save = EventTypes.SAVE
SaveChanges = EventTypes.SAVE_CHANGES
ValidateOnSave = EventTypes.VALIDATE_ON_SAVE
Delete = EventTypes.DELETE
Update = EventTypes.UPDATE
Restore = EventTypes.RESTORE
Before = ActionDirections.BEFORE
After = ActionDirections.AFTER

ActionFunc = TypeVar("ActionFunc", bound=Any)
HookErrorHandler = Callable[[Exception], BaseException]


def check_on_hook_error(on_hook_error: Any) -> None:
    """`on_hook_error` is either `None` or a callable taking the hook's
    exception and returning (or raising) the exception to propagate."""
    if on_hook_error is not None and not callable(on_hook_error):
        raise QueryError(
            f"on_hook_error must be callable or None, got {on_hook_error!r}",
            hint="Pass a callable taking an Exception and returning an "
            "exception, or None.",
        )


async def _run_hook(
    hook: Callable[..., Any],
    instance: "Document",
    on_hook_error: HookErrorHandler | None,
) -> None:
    is_async = inspect.iscoroutinefunction(hook)
    if on_hook_error is None:
        if is_async:
            await hook(instance)
        else:
            hook(instance)
        return
    try:
        if is_async:
            await hook(instance)
        else:
            hook(instance)
    except Exception as error:
        mapped = on_hook_error(error)
        if mapped is error:
            raise
        raise mapped from error


# The events a field change hook listens to: the writes that put the whole
# document, not `update()` and not the updates of a query.
_FIELD_CHANGE_EVENTS = (Insert, Replace, Save, SaveChanges)
# The events after which the files a field no longer names are removed.
_FLUSH_EVENTS = frozenset({Insert, Replace, Save, SaveChanges, Update})


def _check_skip_list(skip_actions: Any) -> None:
    """`skip_actions` is a list of directions (`Before`, `After`) and hook
    names. A text is not a list (it would be read letter by letter: 2.2.0
    skipped the before hooks for `"BEFORE"` by a substring test, which is not
    a rule), and an item that is neither a direction nor a name is a mistake,
    not something to ignore."""
    if isinstance(skip_actions, str) or not isinstance(
        skip_actions, (list, tuple, set, frozenset)
    ):
        raise QueryError(
            f"skip_actions must be a list, got {skip_actions!r}",
            hint="Pass a list of directions and hook names, for example "
            "skip_actions=[Before] or skip_actions=['my_hook'].",
        )
    for item in skip_actions:
        if not isinstance(item, (ActionDirections, str)):
            raise QueryError(
                f"skip_actions holds {item!r}: only directions (Before, "
                "After) and hook names are allowed",
                hint="Pass Before, After or the name of a hook function.",
            )


def check_skip_names(
    document_class: "type[Document]",
    skip_actions: "Collection[ActionDirections | str] | None",
) -> None:
    """A name in `skip_actions` is the name of a hook of the class whose
    hooks run, `document_class`; any other name is a mistake, not something to
    ignore: a typo would skip nothing, silently. The hooks of the
    class are looked up only for a name that is not a direction. The list
    has the shape `resolve_skip` checks."""
    if skip_actions is None:
        return
    directions = tuple(ActionDirections)
    names: list[str] | None = None
    for item in skip_actions:
        if item in directions:
            continue
        if names is None:
            names = ActionRegistry.hook_names(document_class)
        if item in names:
            continue
        class_name = document_class.__name__
        hint = (
            f"Pass Before, After or the name of a hook of {class_name}: "
            f"{', '.join(names)}."
            if names
            else f"Pass Before or After: {class_name} has no hooks to name."
        )
        raise QueryError(
            f"skip_actions names {item!r}, which is neither a direction "
            f"nor a hook of {class_name}",
            hint=hint,
        )


def resolve_skip(
    skip_actions: "list[ActionDirections | str] | None",
    skip_actions_on: "SkipActionsOn | None",
) -> "tuple[list[ActionDirections | str], bool]":
    """Turn the skip choice of a write into what to do.

    Only None means "not given". The two parameters are two ways to say
    the same thing, so they never go together, an empty list and `OWNER`
    included (a `QueryError`, "use one"):

    ```python
    await doc.save(skip_actions=[Before])  # the owner, these hooks
    await doc.save(skip_actions_on=SkipActionsOn.OWNER)  # no hook runs
    await doc.save(skip_actions_on=SkipActionsOn.OWNER_AND_LINKS)
    ```

    `skip_actions_on` is a `SkipActionsOn` member; a string (also "OWNER"
    or "OWNER_AND_LINKS") or anything else is a `QueryError`. The names in
    `skip_actions` are checked against the class of each document by
    `check_skip_names`.

    :param skip_actions: directions and hook names to skip on the owner.
    :param skip_actions_on: `OWNER` or `OWNER_AND_LINKS`.
    :return: the list to skip on the owner (a new list), and whether the
        actions of the linked documents are skipped too.
    """
    if skip_actions is not None:
        _check_skip_list(skip_actions)
    if skip_actions_on is None:
        return ([] if skip_actions is None else list(skip_actions)), False
    if not isinstance(skip_actions_on, SkipActionsOn):
        raise QueryError(
            "skip_actions_on must be SkipActionsOn.OWNER or "
            f"SkipActionsOn.OWNER_AND_LINKS, got {skip_actions_on!r}",
            hint="Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS.",
        )
    if skip_actions is not None:
        raise QueryError(
            "skip_actions and skip_actions_on cannot go together, use one: "
            "skip_actions lists the directions or hook names to skip on the "
            "owner, skip_actions_on=SkipActionsOn.OWNER skips every action "
            "of the owner, SkipActionsOn.OWNER_AND_LINKS those of the "
            "linked documents too",
            hint="Use only one of them: skip_actions or skip_actions_on.",
        )
    return [Before, After], skip_actions_on is SkipActionsOn.OWNER_AND_LINKS


_Table = dict[EventTypes, dict[ActionDirections, list[Callable]]]


@dataclass(frozen=True, slots=True)
class HookInfo:
    """What a hook says of itself, read without running it: its name, its
    docstring, the direction and the events it is registered for. A hook that
    has no name (for example a `functools.partial`) cannot be read: `name` is
    None and nothing else is guessed."""

    name: str | None
    direction: ActionDirections
    events: tuple[EventTypes, ...]
    doc: str | None


class ActionRegistry:
    """The hooks of every document class, by class, event and direction, in
    the order they were registered. One object for the whole process. A class
    is held weakly: when a class is collected, its hooks go with it."""

    _actions: ClassVar["weakref.WeakKeyDictionary[type, _Table]"] = (
        weakref.WeakKeyDictionary()
    )

    @classmethod
    def clean_actions(cls, document_class: type["Document"]) -> None:
        cls._actions.pop(document_class, None)

    @classmethod
    def add_action(
        cls,
        document_class: type["Document"],
        event_types: list[EventTypes],
        action_direction: ActionDirections,
        funct: Callable,
    ) -> None:
        table = cls._actions.get(document_class)
        if table is None:
            table = {
                event: {direction: [] for direction in ActionDirections}
                for event in EventTypes
            }
            cls._actions[document_class] = table
        for event in event_types:
            table[event][action_direction].append(funct)

    @classmethod
    def get_action_list(
        cls,
        document_class: type["Document"],
        event_type: EventTypes,
        action_direction: ActionDirections,
    ) -> list[Callable]:
        table = cls._actions.get(document_class)
        if table is None:
            return []
        return table[event_type][action_direction]

    @classmethod
    def hook_names(cls, document_class: type["Document"]) -> list[str]:
        """The names of the hooks of a class (any event, any direction),
        sorted, each once: what `skip_actions` may name."""
        return sorted(
            {
                hook.name
                for hook in cls.hooks_of(document_class)
                if hook.name is not None
            }
        )

    @classmethod
    def hooks_of(cls, document_class: type["Document"]) -> list[HookInfo]:
        """The hooks of a class, each once, with the events they listen to.
        They are only read, never called."""
        table = cls._actions.get(document_class, {})
        found: dict[int, tuple[Callable, ActionDirections, list[EventTypes]]]
        found = {}
        for event, directions in table.items():
            for direction, hooks in directions.items():
                for hook in hooks:
                    _, _, events = found.setdefault(
                        id(hook), (hook, direction, [])
                    )
                    events.append(event)
        infos = []
        for hook, direction, events in found.values():
            name = getattr(hook, "__name__", None)
            readable = isinstance(name, str)
            infos.append(
                HookInfo(
                    name=name if readable else None,
                    direction=direction,
                    events=tuple(events),
                    doc=inspect.getdoc(hook) if readable else None,
                )
            )
        return infos

    @classmethod
    async def run_actions(
        cls,
        instance: "Document",
        event_type: EventTypes,
        action_direction: ActionDirections,
        exclude: list[ActionDirections | str],
        *,
        on_hook_error: HookErrorHandler | None = None,
    ) -> None:
        check_on_hook_error(on_hook_error)
        if action_direction in exclude:
            return
        hooks = [
            hook
            for hook in cls.get_action_list(
                instance.__class__, event_type, action_direction
            )
            if getattr(hook, "__name__", None) not in exclude
        ]
        index = 0
        total = len(hooks)
        while index < total:
            hook = hooks[index]
            if _runs_in_group(hook):
                group: list[Callable[..., Any]] = []
                while index < total and _runs_in_group(hooks[index]):
                    group.append(hooks[index])
                    index += 1
                if len(group) == 1:
                    await _run_hook(group[0], instance, on_hook_error)
                else:
                    await gather_all(
                        [
                            _run_hook(item, instance, on_hook_error)
                            for item in group
                        ]
                    )
            else:
                if _is_due(hook, instance):
                    await _run_hook(hook, instance, on_hook_error)
                index += 1


def _runs_in_group(hook: Callable) -> bool:
    """A parallel mark counts only on an async hook."""
    return bool(getattr(hook, "parallel", False)) and (
        inspect.iscoroutinefunction(hook)
    )


def _events_of(items: Collection[Any]) -> list[EventTypes]:
    """The flat list of events of the arguments of a mark decorator: each
    argument is an event, or a list, tuple, set or frozenset of events."""
    flat: list[EventTypes] = []
    if isinstance(items, str):
        # a plain string is one event, not a row of letters
        items = (items,)
    for item in items:
        members = (
            item
            if isinstance(item, (list, tuple, set, frozenset))
            else (item,)
        )
        for member in members:
            flat.append(_event(member))
    return flat


def _event(value: Any) -> EventTypes:
    """An event is a member of EventTypes; a string is not accepted (use the
    enum, not a magic string)."""
    if isinstance(value, EventTypes):
        return value
    names = ", ".join(
        "".join(word.title() for word in event.name.split("_"))
        for event in EventTypes
    )
    raise ModelError(
        f"{value!r} is not an event; use one of the events of beanie "
        f"({names}) or a list of them, not a string",
        hint="Use one of the events, for example Insert, Replace, Save, Delete, Update.",
    )


def _direction(value: Any) -> ActionDirections:
    """A direction is a member of ActionDirections; a string is not accepted."""
    if isinstance(value, ActionDirections):
        return value
    raise ModelError(
        f"{value!r} is not a direction; use Before or After, not a string",
        hint="Use Before or After, for example @before_event(Insert).",
    )


def _refuse_second_mark(function: Callable) -> None:
    if hasattr(function, "has_action"):
        raise ModelError(
            f"{getattr(function, '__qualname__', function)!r} is a hook "
            "already: a function is either a before hook or an after hook "
            "and takes one mark decorator",
            hint="Use a function for one hook only, and one mark decorator on it.",
        )


def register_action(
    event_types: tuple[list[EventTypes] | EventTypes, ...],
    action_direction: ActionDirections,
    *,
    parallel: bool = False,
) -> Callable[[ActionFunc], ActionFunc]:
    """Mark a function as a hook of `event_types` in `action_direction`. The
    function is not wrapped and not registered: the initializer of a document
    class reads the marks `has_action`, `event_types`, `action_direction` and
    `parallel`."""
    events = _events_of(event_types)
    if not events:
        raise ModelError(
            "a hook is marked with no event: it would never run",
            hint="Name the events, for example @before_event(Insert) or "
            "@after_event(Save, Update).",
        )
    direction = _direction(action_direction)

    def decorator(function: ActionFunc) -> ActionFunc:
        _refuse_second_mark(function)
        if parallel and not inspect.iscoroutinefunction(function):
            raise ModelError(
                f"{getattr(function, '__qualname__', function)!r} is marked "
                "parallel=True but is not an async function: it would run "
                "one after the other",
                hint="Make the hook `async def`, or drop parallel=True.",
            )
        function.has_action = True
        function.event_types = events
        function.action_direction = direction
        function.parallel = parallel
        return function

    return decorator


def before_event(
    *args: list[EventTypes] | EventTypes, parallel: bool = False
) -> Callable[[ActionFunc], ActionFunc]:
    return register_action(args, Before, parallel=parallel)


def after_event(
    *args: list[EventTypes] | EventTypes, parallel: bool = False
) -> Callable[[ActionFunc], ActionFunc]:
    return register_action(args, After, parallel=parallel)


def before_field_change(*fields: str) -> Callable[[ActionFunc], ActionFunc]:
    """Mark a function as a before hook of the writes of a whole document
    (insert, replace, save, save_changes) that runs only when one of
    `fields` changed since the last save or load. A field is named by its
    Python name or its alias, a dotted path names a part of a nested value.

    A document without a baseline (state management off, never saved or
    loaded) counts as changed, so the hook runs. Like the other marks it only
    marks the function (`watched_fields`) and returns it: the runner of the
    hooks asks whether a watched field changed when the hook's turn comes.
    """

    def decorator(function: ActionFunc) -> ActionFunc:
        marked = register_action(_FIELD_CHANGE_EVENTS, Before)(function)
        marked.watched_fields = fields
        return marked

    return decorator


def _is_due(hook: Callable, document: Any) -> bool:
    """A hook that watches fields is due when one of them changed; any other
    hook is always due."""
    fields = getattr(hook, "watched_fields", None)
    if fields is None:
        return True
    changed = document.beanie_state._differing(fields)
    return changed is None or bool(changed)


# where the after hooks of a write wait, in the order they were made
AfterSink = list[Callable[[], Awaitable[None]]]


class AfterWrite:
    """What a write does once the database has applied it (`run_write` in
    `beanie._odm.write_call` makes one for every write of a document).

    A call that is given a `bulk_writer` only queues the write. The baseline
    of the document, the file work, the new revision id in memory and the
    after hooks wait for the moment the writer knows the operation was
    applied; the writer then calls `run()` once.
    """

    def __init__(
        self,
        owner: Any,
        event_type: EventTypes | None,
        skipped: list[ActionDirections | str],
        removes_row: bool = False,
        *,
        session: "AsyncClientSession | None" = None,
        on_hook_error: HookErrorHandler | None = None,
    ) -> None:
        self.owner = owner
        self.event_type = event_type
        self.skipped = skipped
        # a delete that removes the row for real (not a soft delete)
        self.removes_row = removes_row
        self.session = session
        self.on_hook_error = on_hook_error
        # set by the code that queues the operation: the immutable snapshot
        # tree captured when the operation was queued
        self.snapshot: Any = None
        self.revision: UUID | None = None
        # the soft delete mark to put on the object, in a one-item tuple
        # (the value can be None: the mark is removed)
        self.mark: tuple[datetime | None] | None = None
        # the skip list for the after hooks of the Update event, when the
        # write goes through an update; None when it does not
        self.update_skipped: list[ActionDirections | str] | None = None
        # the write found its row by the revision of the document: when the
        # database matches no row for it, the write did not happen
        self.checks_revision = False
        self.expected_revision: UUID | None = None
        # a queued operation has taken this work
        self.taken = False
        self._done = False

    def hand_over(self) -> Callable[[], Awaitable[None]]:
        """Give `run` to the operation that is put on the writer for this
        write: the writer calls it when the database has applied the
        operation. After this the call knows an operation waits for it."""
        self.taken = True
        return self.run

    async def run(self) -> None:
        """Do the work once. The steps that cannot fail and that record what
        the database did (the baseline, the new revision id) come first, so
        a failing file store or hook cannot leave the memory behind the row.
        Then every step runs, also when an earlier one failed; the first
        error is raised and the others are notes on it. A cancellation is
        raised at once."""
        if self._done:
            return
        self._done = True
        owner = self.owner
        if self.mark is not None:
            owner._set_deleted_at(self.mark[0])
        if self.snapshot is not None:
            owner.beanie_state._record(self.snapshot)
        if self.event_type is not EventTypes.VALIDATE_ON_SAVE:
            from beanie._odm.lifecycle import settle

            settle(owner, self.event_type is Delete and self.removes_row)
        if self.revision is not None:
            owner.beanie_revision_id = self.revision
        errors: list[Exception] = []

        async def step(work: Callable[[], Awaitable[None]]) -> None:
            try:
                await work()
            except Exception as error:
                errors.append(error)

        if self.event_type is not None and file_fields(type(owner)):
            event = self.event_type
            await step(
                lambda: _settle_files(
                    owner, event, self.removes_row, session=self.session
                )
            )
        if self.update_skipped is not None:
            update_skipped = self.update_skipped
            await step(
                lambda: run_hooks(
                    owner,
                    Update,
                    After,
                    update_skipped,
                    on_hook_error=self.on_hook_error,
                )
            )
        if self.event_type is not None:
            event_type = self.event_type
            await step(
                lambda: run_hooks(
                    owner,
                    event_type,
                    After,
                    self.skipped,
                    on_hook_error=self.on_hook_error,
                )
            )
        if errors:
            first = errors[0]
            for other in errors[1:]:
                first.add_note(f"{type(other).__name__}: {other!r}")
            raise first


async def run_hooks(
    document: "Document",
    event: EventTypes,
    direction: ActionDirections,
    skipped: list[ActionDirections | str],
    *,
    on_hook_error: HookErrorHandler | None = None,
) -> None:
    """The hooks of one event and direction of one document: the one place of
    the ODM that calls `ActionRegistry.run_actions` for a write. `run_write`,
    the plan of a cascade and the work after a queued write all come here."""
    await ActionRegistry.run_actions(
        document,
        event,
        direction,
        skipped,
        on_hook_error=on_hook_error,
    )


async def _settle_files(
    owner: Any,
    event_type: EventTypes,
    removes_row: bool,
    *,
    session: "AsyncClientSession | None" = None,
) -> None:
    """The file work after a write: files that no field names any more are
    removed after a write of the document; the files of a document are
    released after a delete that removed the row.

    GridFS is not transactional in MongoDB: while `session.in_transaction`
    is true, GridFS bytes are left intact so an abort or write-conflict retry
    cannot destroy live committed files. Orphans left after a commit are
    cleaned by `StoredFile.remove_orphans`."""
    if session is not None and session.in_transaction:
        return
    if event_type in _FLUSH_EVENTS:
        await flush_stale(owner)
    elif event_type is Delete and removes_row:
        await release_files(owner)

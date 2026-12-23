import copy
import logging
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from functools import wraps
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar, cast

from pydantic import BaseModel
from typing_extensions import ParamSpec

from beanie._odm.companions import companions_of
from beanie._odm.lifecycle import Lifecycle, Origin, marks_of
from beanie._odm.refresh import copy_keeping_links
from beanie._odm.stored_keys import DELETED_FIELD, REVISION_FIELD
from beanie._odm.utils.close_match import close_match, close_text
from beanie._odm.utils.encoder import take_snapshot
from beanie._odm.utils.error_context import E, with_place
from beanie._odm.utils.parsing import (
    _safe_setattr,
    map_paired,
    parse_obj,
)
from beanie._odm.utils.typing import field_names, get_path, stored_path
from beanie.exceptions import (
    BeanieError,
    DocumentGoneError,
    SnapshotAssignmentError,
    SnapshotChangeError,
    StateManagementOffError,
    StateNotSavedError,
    StatePreviousOffError,
    UsageError,
)

if TYPE_CHECKING:
    from beanie.documents import AsyncDocMethod, Document

logger = logging.getLogger(__name__)

P = ParamSpec("P")
R = TypeVar("R")
_B = TypeVar("_B", bound=BeanieError)


def _same(first: Any, second: Any) -> bool:
    if first is None or second is None:
        return first is second
    return bool(first.equals(second))


_NO_ASSIGN = (
    "beanie_state.%s cannot be assigned, the snapshot is kept by Beanie."
)
_NO_ASSIGN_HINT = (
    "Use snapshot() to take the current values as the saved state or "
    "rollback() to put the saved values back."
)


def _refuse(copy: "_SnapshotDict | _SnapshotList") -> NoReturn:
    raise with_place(
        SnapshotChangeError(
            f"beanie_state.{copy._what} is a copy of the snapshot that "
            "Beanie keeps, and it is read-only: changing it would not "
            "change the state of the document.",
            hint=_NO_ASSIGN_HINT
            + " For a changeable copy use dict(...), list(...) or "
            "copy.deepcopy(...).",
        ),
        model=copy._model,
        document_id=copy._document_id,
    )


def _refusing(name: str) -> Any:
    """A method of a read-only copy that changes nothing and raises."""

    def refuse(self: Any, *args: Any, **kwargs: Any) -> NoReturn:
        _refuse(self)

    refuse.__name__ = name
    return refuse


def _plain_dict(self: "_SnapshotDict") -> tuple[Any, ...]:
    return (dict, (dict(self),))


def _plain_list(self: "_SnapshotList") -> tuple[Any, ...]:
    return (list, (list(self),))


class _SnapshotDict(dict[str, Any]):
    """A read-only copy of the snapshot (or of a part of it) handed out by
    `beanie_state.saved_state` and `previous_saved_state`. Every action
    that changes it raises a `SnapshotChangeError`. A copy of it
    (`copy.copy`,
    `copy.deepcopy`, pickle) is a plain dict."""

    _what = "saved_state"
    # the place of the document that the copy comes from: the class and the
    # id, not the document (a copy must not keep it alive)
    _model: "type[Document] | None" = None
    _document_id: Any = None

    # set from a function, not defined here: the signatures of the
    # actions of dict (and the overloads of `__or__`) cannot be matched by
    # an honest signature of a `dict[str, Any]` subclass
    __setitem__ = _refusing("__setitem__")
    __delitem__ = _refusing("__delitem__")
    update = _refusing("update")
    pop = _refusing("pop")
    popitem = _refusing("popitem")
    setdefault = _refusing("setdefault")
    clear = _refusing("clear")
    __ior__ = _refusing("__ior__")
    __reduce__ = _plain_dict


class _SnapshotList(list[Any]):
    """The same for a list in the snapshot."""

    _what = "saved_state"
    # the place of the document that the copy comes from: the class and the
    # id, not the document (a copy must not keep it alive)
    _model: "type[Document] | None" = None
    _document_id: Any = None

    __setitem__ = _refusing("__setitem__")
    __delitem__ = _refusing("__delitem__")
    append = _refusing("append")
    extend = _refusing("extend")
    insert = _refusing("insert")
    pop = _refusing("pop")
    remove = _refusing("remove")
    clear = _refusing("clear")
    sort = _refusing("sort")
    reverse = _refusing("reverse")
    __iadd__ = _refusing("__iadd__")
    __imul__ = _refusing("__imul__")
    __reduce__ = _plain_list


def _guarded(value: Any, what: str, owner: "Document | None") -> Any:
    """`value` (a dict made from a snapshot) with every dict and list in it
    replaced by a read-only one that knows the place of `owner`."""
    out: _SnapshotDict | _SnapshotList
    if type(value) is dict:
        out = _SnapshotDict(
            (k, _guarded(v, what, owner)) for k, v in value.items()
        )
    elif type(value) is list:
        out = _SnapshotList(_guarded(v, what, owner) for v in value)
    else:
        return value
    out._what = what
    if owner is not None:
        out._model = type(owner)
        out._document_id = owner.id
    return out


def _view(
    snapshot: Any, what: str, owner: "Document | None"
) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    return cast("dict[str, Any]", _guarded(snapshot.to_dict(), what, owner))


def _checked_paths(document: Any, paths: Iterable[str]) -> list[str]:
    """`paths` as a list, or a `UsageError` when it is a single string, holds
    something that is not a string, or starts a path with a name the model
    does not have (an answer of "unchanged" would hide the typo)."""
    if isinstance(paths, str):
        raise UsageError(
            f"changed_paths() takes several paths, pass a list: [{paths!r}]",
            hint=f"Pass a list: changed_paths([{paths!r}]).",
        )
    wanted = list(paths)
    known = field_names(document)
    open_model = document.model_config.get("extra") == "allow"
    for path in wanted:
        if not isinstance(path, str):
            raise UsageError(
                f"changed_paths() paths must be strings, got {path!r}",
                hint="Write each path as text, for example 'address.city'.",
            )
        first = path.partition(".")[0]
        if first in known or open_model:
            continue
        raise UsageError(
            f"{type(document).__name__} has no field '{first}'"
            f"{close_text(close_match(first, known))}",
            hint="Start the path with the name of a field of the model; check the spelling.",
        )
    return wanted


def encode_tree(document: Any, keep_nulls: bool) -> Any:
    """The document as a snapshot tree, without `revision_id`, which
    changes on every write and is not a field the user changed.

    The rule for encoding a document, for every write path:

    - to COMPARE (is the document changed, what did a hook change, what
      changed since the last save) encode it into a tree, with this
      function. Trees are compared strictly by what is stored: another
      stored type or value is a change (`1` and `1.0`, `Decimal128`
      `1.0` and `1.00`), the same stored form is not (a tuple and a list,
      an enum member and its value, `ObjectId` and `PydanticObjectId`).
    - to SEND (insert, replace, save, the payload of `$set`) encode it into
      a dict with `Encoder.dump`, which is what pymongo takes.

    Do not compare two dicts of encoded documents with `==`: Python
    treats `1` and `1.0` as equal, the database does not.
    """
    return take_snapshot(document, keep_nulls)


@dataclass(slots=True)
class Baseline:
    """The two snapshots of a document, `saved` and `previous` (native
    snapshot trees, see beanie_core.Snapshot). The document owns them
    (through its companions); every `DocumentState` that
    `Document.beanie_state` hands out shares them."""

    saved: Any = None
    previous: Any = None


def _unbound_state(saved: Any, previous: Any) -> "DocumentState":
    state = DocumentState(None)
    state._base = Baseline(saved, previous)
    return state


class DocumentState:
    """Tracks a document's field values as of its last save, so callers can
    ask what changed (`changes()`), whether anything changed at all
    (`is_changed`), or undo in-memory edits back to that snapshot
    (`rollback`) - without a round-trip to the database.

    Exposed as `Document.beanie_state` - not `.state`, since a Document
    subclass is free to declare its own field named `state` (and several
    of this project's own test fixtures do).
    """

    __slots__ = ("__weakref__", "_base", "_document_or_none")

    def __init__(self, document: "Document | None") -> None:
        # A strong reference: a chain such as
        # `(await Doc.get(id)).beanie_state.is_changed` works with a document
        # nobody else holds. The document holds its `Baseline` and only a
        # weak reference to its state (see `tracked_state`), so there is no
        # cycle and a document is freed without the garbage collector
        # once nobody holds its state either. A state with no document (None)
        # is one that was copied or unpickled.
        self._document_or_none = document
        self._base = Baseline()

    @property
    def lifecycle(self) -> Lifecycle:
        """Where the document is in its life: NEW, QUEUED, STORED, MARKED or
        REMOVED. It changes only after the database answered a write (or a
        writer applied it) and when a row is read."""
        return marks_of(self._document).lifecycle

    @property
    def origin(self) -> Origin:
        """BUILT (made by the caller) or LOADED (parsed from a row of the
        database)."""
        return marks_of(self._document).origin

    @property
    def saved_state(self) -> dict[str, Any] | None:
        """The document as of its last save, as a read-only copy: changing
        it raises `SnapshotChangeError`, because it would not change the
        state."""
        self._ensure_enabled()
        return _view(self._base.saved, "saved_state", self._owner())

    @saved_state.setter
    def saved_state(self, value: dict[str, Any] | None) -> None:
        raise self._placed(
            SnapshotAssignmentError(
                _NO_ASSIGN % "saved_state", hint=_NO_ASSIGN_HINT
            )
        )

    @property
    def previous_saved_state(self) -> dict[str, Any] | None:
        """The snapshot before the last one (`state_management_save_previous`),
        as a copy, see `saved_state`."""
        self._ensure_enabled()
        return _view(
            self._base.previous, "previous_saved_state", self._owner()
        )

    @previous_saved_state.setter
    def previous_saved_state(self, value: dict[str, Any] | None) -> None:
        raise self._placed(
            SnapshotAssignmentError(
                _NO_ASSIGN % "previous_saved_state", hint=_NO_ASSIGN_HINT
            )
        )

    @property
    def deleted_at(self) -> Any:
        """The value of the deletion mark of the document (None: not marked,
        or the class has no soft delete). On the class, the same name is a
        reference to the stored key (`Note.beanie_state.deleted_at`)."""
        return getattr(self._document, DELETED_FIELD, None)

    @property
    def revision_id(self) -> Any:
        """The revision of the document (None: not saved yet, or the class
        keeps no revision). On the class, the same name is a reference to the
        stored key."""
        return getattr(self._document, REVISION_FIELD, None)

    def _placed(self, error: E) -> E:
        """`error` with the place of the document of this state, when the
        document is still there."""
        owner = self._owner()
        if owner is None:
            return error
        return with_place(error, model=type(owner), document_id=owner.id)

    @property
    def _document(self) -> "Document":
        document = self._document_or_none
        if document is None:
            raise DocumentGoneError(
                "this state was copied or unpickled alone and has no document",
                hint="Use document.beanie_state of the document instead of a copy of its state.",
            )
        return document

    def _owner(self) -> "Document | None":
        """The document this state is bound to, None for a state that was
        copied or unpickled alone."""
        return self._document_or_none

    def __reduce__(self) -> tuple[Any, ...]:
        # The copy carries the baseline only: its document is the one of
        # the document that is copied with it, or none.
        return (_unbound_state, (self._base.saved, self._base.previous))

    def __eq__(self, other: object) -> bool:
        # Value equality on saved/previous only - not _document, which
        # would recurse back into Document.__eq__ (pydantic compares
        # private attributes too, and every Document owns exactly one
        # DocumentState). Two documents with identical field values but
        # separately-constructed DocumentState instances must still
        # compare equal, matching the plain-dict-pair this replaced.
        # `other is None` covers a document whose state was never
        # touched (still None) against one that was - which state got
        # lazily created shouldn't affect Document equality.
        if other is None:
            return self._base.saved is None and self._base.previous is None
        if not isinstance(other, DocumentState):
            return NotImplemented
        return _same(self._base.saved, other._base.saved) and _same(
            self._base.previous, other._base.previous
        )

    # Equal by value and changing with the document: a hash would break in a
    # set or as a key. Said here, not left to the missing `__hash__` that
    # `__eq__` takes away.
    __hash__ = None  # type: ignore[assignment]

    def _current(self) -> Any:
        document = self._document
        return encode_tree(document, document.beanie_model.settings.keep_nulls)

    def snapshot(self) -> None:
        """Record the document's current field values as the new saved
        state - the baseline `is_changed`/`changes()` compare later
        edits against. A document with no `id` yet has no database row
        to compare against, so it's left alone until one is assigned.

        The snapshot before it (`previous_saved_state`) moves back only
        when there was something to save: when the document is equal to
        the saved state, both snapshots stay as they are.

        With state management off it raises `StateManagementOffError`.
        """
        self._ensure_enabled()
        self._record()

    def _capture(self) -> Any:
        """Capture an immutable snapshot of the document now, or `None` when
        state management is off or the document has no id yet."""
        document = self._document
        if (
            not document.beanie_model.use_state_management
            or document.id is None
        ):
            return None
        return self._current()

    def _record(self, snapshot: Any = None) -> None:
        """`snapshot()` for the write paths, which run for every document:
        nothing happens when state management is off."""
        document = self._document
        if (
            not document.beanie_model.use_state_management
            or document.id is None
        ):
            return
        current = self._current() if snapshot is None else snapshot
        if self._base.saved is not None and not self._differs(current):
            return
        if document._state_management_save_previous():
            self._base.previous = self._base.saved
        self._base.saved = current

    def _adopt(self, loaded: "DocumentState") -> None:
        """Take the saved state of `loaded`, a fresh load of the same
        document, as the saved state of this one. After a sync the document
        is compared against what the database holds now, so only changes
        made here, and not changes made elsewhere, count as changes.

        When the stored state is the saved state already, both snapshots
        stay."""
        if loaded._base.saved is None:
            return
        if self._base.saved is not None and self._base.saved.equals(
            loaded._base.saved
        ):
            return
        if self._document._state_management_save_previous():
            self._base.previous = self._base.saved
        self._base.saved = loaded._base.saved

    def _refusal(self, error: type[_B], message: str, hint: str) -> _B:
        document = self._document
        return with_place(
            error(message, hint=hint),
            model=type(document),
            document_id=document.id,
        )

    def _ensure_enabled(self) -> None:
        """Refuse with `StateManagementOffError` when state management is off
        for the class. A state of no document (copied or unpickled alone)
        cannot tell and passes."""
        owner = self._owner()
        if owner is not None and not owner.beanie_model.use_state_management:
            raise self._refusal(
                StateManagementOffError,
                "State management is turned off for this document",
                "Set use_state_management = True in the Settings of the class.",
            )

    def _ensure_saved(self) -> None:
        self._ensure_enabled()
        if self._base.saved is None:
            raise self._refusal(
                StateNotSavedError,
                "No state was saved",
                "Load the document from the database or save it first; the state is taken then.",
            )

    def _ensure_previous_saved(self) -> None:
        if not self._document._state_management_save_previous():
            raise self._refusal(
                StatePreviousOffError,
                "This document's state management has save_previous "
                "turned off, so there is no previous snapshot to compare "
                "against",
                "Set state_management_save_previous = True in the Settings of the class.",
            )

    def _differs(self, current: Any) -> bool:
        """Is `current` (a snapshot of the document now) different from the
        saved one."""
        return not self._base.saved.equals(current)

    def _diff(
        self,
        saved: Any,
        current: Any,
        report: bool = False,
    ) -> dict[str, Any]:
        """The paths that differ between the saved values and `current`,
        each with its new value in the stored form. `report` makes the
        answer one for a person: a key that is gone shows as None, at its
        own dotted path. A write asks for the plain answer."""
        return cast(
            "dict[str, Any]",
            saved.changes(
                current,
                self._document._state_management_replace_objects(),
                report,
            ),
        )

    def _reading(self, saved: Any, current: Any) -> dict[str, Any]:
        """The changes for a reader: one rule for every class (a key that
        is gone is named with None at its dotted path), in the stored
        form. The names are the stored names."""
        return self._diff(saved, current, report=True)

    def _field_values(
        self, stored: dict[str, Any], holder: Any
    ) -> dict[str, Any]:
        """`stored` (a reading) with the values of the fields that `holder`
        (a document) holds at its paths: `Decimal("2")`, the enum member,
        the UUID, a set; not the forms the database stores. A nested model
        stays in the stored form."""
        return {
            path: None
            if value is None
            else _field_value(get_path(holder, path), value)
            for path, value in stored.items()
        }

    @property
    def is_changed(self) -> bool:
        self._ensure_saved()
        return self._differs(self._current())

    def _pending_update(self) -> tuple[dict[str, Any], list[str]] | None:
        """The update that `save_changes` would send, computed from a single
        encode of the document: the `$set` recipe, and the names of the top
        level keys that the `$unset` part removes. None when the document is
        unchanged. Both parts are empty when the states differ only by a
        null that is new and is not stored."""
        self._ensure_saved()
        saved = self._base.saved
        current = self._current()
        if not self._differs(current):
            return None
        return (
            self._diff(saved, current),
            list(saved.removed_keys(current)),
        )

    def _pending_changes(self) -> dict[str, Any] | None:
        """The `$set` part of the update, or None when the document is not
        changed."""
        update = self._pending_update()
        return None if update is None else update[0]

    @property
    def has_pending_write(self) -> bool:
        """Does `save_changes()` send an update: a `$set` part or an `$unset`
        part that is not empty."""
        update = self._pending_update()
        return update is not None and bool(update[0] or update[1])

    @property
    def has_changed(self) -> bool:
        self._ensure_saved()
        self._ensure_previous_saved()
        if self._base.previous is None:
            return False
        return not self._base.previous.equals(self._base.saved)

    def changed_paths(self, paths: Iterable[str]) -> set[str] | None:
        """
        Which of `paths` (dotted; the first segment may be a field's name
        or its alias) hold a different value now than at the last save or
        load. The result uses the strings that were passed in.

        Compares the values at those paths directly against the state
        snapshot, so unrelated fields never leak in: unlike
        `changes()`, a top-level key that disappeared (e.g. a field
        turning `None` under `keep_nulls=False`) does not make everything
        look changed. A missing value counts as `None`.

        `paths` must be a list (or other iterable) of strings, and the first
        segment of each must name a field of the model (unless the model
        allows extra fields); a single string, a non-string item or an
        unknown first segment raises `UsageError`; the message names a close
        name ("Did you mean ...?"), and the hint says what to pass instead.

        Returns `None` when there is no baseline to compare against: the
        document was never saved or loaded through Beanie. What "unknown"
        means is up to the caller. With state management off it raises
        `StateManagementOffError`.
        """
        self._ensure_enabled()
        return self._differing(paths)

    def _differing(self, paths: Iterable[str]) -> set[str] | None:
        """`changed_paths()` for the hooks and the embedding, which run for
        every document: `None` also when state management is off."""
        document = self._document
        wanted = _checked_paths(document, paths)
        if (
            not document.beanie_model.use_state_management
            or self._base.saved is None
        ):
            return None
        current = self._current()
        saved = self._base.saved
        stored = [stored_path(document, path) for path in wanted]
        return {wanted[i] for i in saved.differing(current, stored)}

    def changes(self) -> dict[str, Any]:
        self._ensure_saved()
        return self._field_values(
            self._reading(self._base.saved, self._current()), self._document
        )

    def previous_changes(self) -> dict[str, Any]:
        self._ensure_saved()
        self._ensure_previous_saved()
        if self._base.previous is None:
            return {}
        stored = self._reading(self._base.previous, self._base.saved)
        if not stored:
            return stored
        document = self._document
        saved = parse_obj(
            type(document), self._base.saved.to_dict(), track=False
        )
        return self._field_values(stored, saved)

    def rollback(self) -> None:
        self._ensure_saved()
        if not self.is_changed:
            return
        # The snapshot holds database keys (aliases) and encoded values, so
        # it is read back the way a document is read from the database: that
        # gives the right field names and types, nested models included. A
        # field that is not stored (`exclude=True`) was not in the snapshot
        # and is left as it is.
        document = self._document
        restored = parse_obj(
            type(document), self._base.saved.to_dict(), track=False
        )

        def copy() -> None:
            for name, field in type(document).model_fields.items():
                if not field.exclude:
                    _safe_setattr(
                        document, name, getattr(restored, name), True
                    )

        copy_keeping_links(
            document,
            cast("Document", restored),
            copy,
            leave={
                name
                for name, field in type(document).model_fields.items()
                if field.exclude
            },
        )


def _field_value(held: Any, stored: Any) -> Any:
    """The value a document holds, given as the change; where the document
    has no place for the path (a dict key that is not text) or the value is
    a nested model, the stored form."""
    return map_paired(held, stored, _held_or_stored)


def _held_or_stored(held: Any, stored: Any) -> Any:
    if held is None or isinstance(held, BaseModel):
        return stored
    return copy.deepcopy(held)


def require_saved_state(
    f: "AsyncDocMethod[P, R]",
) -> "AsyncDocMethod[P, R]":
    @wraps(f)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        cast("Document", args[0]).beanie_state._ensure_saved()
        return await f(*args, **kwargs)

    return wrapper


def tracked_state(document: "Document") -> DocumentState:
    """The state of `document`, made on the first read rather than in
    `__init__` (an instance built via `model_construct()` never calls it).
    It holds the document and shares the baseline that the document owns.
    The document keeps only a weak reference to it, so the same object comes
    back while someone holds it, and a state nobody holds is made again from
    the baseline. A copy gets its own baseline when it is made
    (`Companions.made_for`)."""
    mine = companions_of(document)
    held = None if mine.state_ref is None else mine.state_ref()
    if held is not None:
        return held
    state = DocumentState(document)
    if mine.baseline is None:
        mine.baseline = state._base
    else:
        state._base = mine.baseline
    mine.state_ref = weakref.ref(state)
    return state

"""What `Document.refresh()` does besides reading the row: the strategy it
asks for, the plan that keeps the unsaved local changes on top of the stored
copy, and the rule for the links of an object when a stored copy is put onto
it.

`refresh()`, `update()` and `state.rollback()` all copy another copy of the
document onto the object. They use the one link rule: a link the object has
fetched stays fetched when the copy points to the same document, and a loaded
back link list is kept (the copy read from the database never has one
loaded)."""

import copy
from collections.abc import Callable, Collection, Mapping
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any

from bson import DBRef
from pydantic import BaseModel, ValidationError

from beanie._deprecation import OldMember
from beanie._odm.fields import Link
from beanie._odm.utils.parsing import _safe_setattr
from beanie._odm.utils.typing import attribute_of
from beanie.exceptions import (
    ApplyChangesError,
    DocumentNotSavedError,
    UpdateError,
)

if TYPE_CHECKING:
    from beanie.documents import Document


def link_ref(value: Any) -> DBRef | None:
    """What a link field value points to: a link, or a fetched document."""
    # a document is told by its `beanie_links`: importing Document here would
    # be a circular import
    if isinstance(value, Link) or hasattr(value, "beanie_links"):
        try:
            return value.to_ref()
        except DocumentNotSavedError:
            return None
    return None


def link_after_sync(local: Any, stored: Any) -> Any:
    """The value of a link field after a sync: the stored one, except that a
    link that is fetched locally stays fetched when the stored link points to
    the same document."""
    if isinstance(stored, list):
        fetched = {
            ref: item
            for item in (local if isinstance(local, list) else [])
            if (ref := link_ref(item)) is not None
        }

        def reuse(item: Any) -> Any:
            ref = link_ref(item)
            return item if ref is None else fetched.get(ref, item)

        return [reuse(item) for item in stored]
    ref = link_ref(stored)
    if ref is not None and ref == link_ref(local):
        return local
    return stored


def copy_keeping_links(
    document: "Document",
    source: "Document",
    copy: Callable[[], None],
    leave: Collection[str] = (),
) -> None:
    """Run `copy`, which puts the fields of `source` onto `document`, then
    set the links by the rule: the link of `source`, except that a fetched
    link of the object stays when `source` points to the same document, and a
    loaded back list stays as it is. A field named in `leave` is not touched
    (the excluded fields of a rollback). A frozen field is written too: the
    values come from a document read from the database."""
    fields = [
        info
        for info in (document.beanie_links.fields or {}).values()
        if info.field_name not in leave
    ]
    before = {
        info.field_name: getattr(document, info.field_name) for info in fields
    }
    copy()
    for info in fields:
        name = info.field_name
        if not info.link_type.is_back:
            _safe_setattr(
                document,
                name,
                link_after_sync(before[name], getattr(source, name)),
                True,
            )
        elif info.link_type.is_list and isinstance(before[name], list):
            _safe_setattr(document, name, before[name], True)


class MergeStrategy(StrEnum):
    """How `Document.refresh` treats unsaved local changes: `REMOTE` drops them,
    `LOCAL` keeps them on top of the stored values. The lower case names of
    Beanie 2 (`local`, `remote`) still work and warn."""

    LOCAL = "local"
    REMOTE = "remote"
    local = OldMember("MergeStrategy.local", "LOCAL")
    remote = OldMember("MergeStrategy.remote", "REMOTE")


def merge_strategy_of(value: Any) -> MergeStrategy:
    """The strategy a `refresh` call asks for: a member of `MergeStrategy`,
    not a string (the enum is a `StrEnum`, so `==` would let one pass)."""
    if not isinstance(value, MergeStrategy):
        raise UpdateError(
            f"invalid merge strategy {value!r}, use MergeStrategy.LOCAL or "
            "MergeStrategy.REMOTE",
            hint="Pass MergeStrategy.LOCAL or MergeStrategy.REMOTE, for example doc.refresh(merge_strategy=MergeStrategy.REMOTE).",
        )
    return value


_Step = tuple[bool, Any]  # (the step is a key of a dict, the key or the name)


def _key_record(key: Any) -> str:
    """How a key of a dict is written in the database: as text."""
    return str(key.value if isinstance(key, Enum) else key)


def _local_step(current: Any, part: str) -> tuple[_Step, Any] | None:
    """What `part` of the path of a change names in `current`: a field of a
    model (by its name or its alias, or an extra field) or a key of a dict
    (by its record in the database). The step and the value there; None when
    `current` has nothing under that name."""
    if isinstance(current, BaseModel):
        name = attribute_of(current, part)
        if name is None and part in (current.model_extra or {}):
            name = part
        if name is None:
            return None
        return (False, name), getattr(current, name)
    if isinstance(current, dict):
        if part in current:
            return (True, part), current[part]
        for key, value in current.items():
            if _key_record(key) == part:
                return (True, key), value
    return None


def _walks(
    current: Any, parts: list[str], steps: list[_Step], names: list[str]
) -> list[tuple[list[_Step], list[str], Any]]:
    """Every way the dotted path `parts` can lead through `current`: a name
    of the path may be one segment or several segments joined (a key of a
    dict can hold a dot). Each answer is the steps, the names (the joined
    segments) and the local value there. A frozen nested model cannot be
    changed leaf by leaf, so a path that goes into one ends at the model."""
    found: list[tuple[list[_Step], list[str], Any]] = []
    for take in range(1, len(parts) + 1):
        name = ".".join(parts[:take])
        step = _local_step(current, name)
        if step is None:
            continue
        key, value = step
        steps_now, names_now = [*steps, key], [*names, name]
        rest = parts[take:]
        if not rest or (
            isinstance(value, BaseModel) and value.model_config.get("frozen")
        ):
            found.append((steps_now, names_now, value))
        else:
            found.extend(_walks(value, rest, steps_now, names_now))
    return found


def _saved_at(saved: Any, names: list[str]) -> Any:
    for name in names:
        if not isinstance(saved, Mapping) or name not in saved:
            return _MISSING
        saved = saved[name]
    return saved


_MISSING = object()


def _differs_from_saved(local: Any, stored: Any) -> bool:
    """Is the local value another one than the saved value? What cannot be
    compared counts as changed."""
    if isinstance(local, BaseModel):
        local = local.model_dump(by_alias=True)
    elif isinstance(local, Enum):
        local = local.value
    try:
        different = local != stored
    except (TypeError, ValueError):
        return True
    return bool(different)


def _plan_local_change(
    document: BaseModel, path: str, stored: Any, saved: Any = None
) -> list[tuple[list[_Step], Any]] | None:
    """The steps from the document to the place a local change is at, and the
    local value there (a copy). The path is text, and a key of a dict may
    hold a dot, so one path can name more than one place: then every place
    whose local value differs from the saved one is a change (the report
    holds one entry for them all). A frozen nested model cannot be changed
    leaf by leaf, so a change inside one is a change of the whole model. A
    change whose path stops at a dict is a removed key (the whole dict is
    planned, also when the key holds a dot) and one whose last name is a
    deleted extra field keeps the stored value. None when the path leads
    nowhere."""
    parts = path.split(".")
    walks = _walks(document, parts, [], [])
    if len(walks) > 1:
        changed = [
            walk
            for walk in walks
            if _differs_from_saved(walk[2], _saved_at(saved, walk[1]))
        ]
        walks = changed or [
            walk
            for walk in walks
            if _differs_from_saved(walk[2], stored) is False
        ]
        if not walks:
            return None
    if walks:
        return [(steps, copy.deepcopy(value)) for steps, _, value in walks]
    # the last name is not there any more: a key removed from a dict is a
    # change of the whole dict (the local dict replaces the stored one); a
    # deleted extra field of a model keeps the stored value
    current: Any = document
    steps: list[_Step] = []
    for part in parts:
        step = _local_step(current, part)
        if step is None:
            if isinstance(current, dict):
                return [(steps, copy.deepcopy(current))]
            return []
        key, current = step
        steps.append(key)
    return None


def plan_local_changes(
    document: BaseModel, changes: dict[str, Any], saved: Any = None
) -> list[tuple[list[_Step], Any] | None]:
    """The plan of every local change, one entry for a frozen nested model
    that holds several; None for a path that leads nowhere. `saved` is the
    saved state as plain values (it settles a path that names more than one
    place)."""
    plan: list[tuple[list[_Step], Any] | None] = []
    seen: set[tuple[tuple[bool, str], ...]] = set()
    for path, stored in changes.items():
        planned = _plan_local_change(document, path, stored, saved)
        if planned is None:
            plan.append(None)
            continue
        for steps, value in planned:
            marker = tuple((is_key, repr(key)) for is_key, key in steps)
            if marker in seen:
                continue
            seen.add(marker)
            plan.append((steps, value))
    return plan


def _apply_hint(error: Exception) -> str:
    """The hint of a local change that cannot be applied, by its cause: a
    frozen field, a value that fails validation, or a stored value of
    another shape."""
    if isinstance(error, ValidationError):
        if any(e["type"].startswith("frozen") for e in error.errors()):
            return "The field is frozen, so the local value cannot be put on it. Use refresh(merge_strategy=MergeStrategy.REMOTE) to take the stored values (local changes are lost), or set the field back to the stored value."
        return "The local value fails the validation of the field. Use refresh(merge_strategy=MergeStrategy.REMOTE) to take the stored values (local changes are lost), or change the local value to one the field accepts."
    return "The stored value has another shape than the local one. Use refresh(merge_strategy=MergeStrategy.REMOTE) to take the stored values (local changes are lost), or fix the field and refresh again."


def apply_local_changes(
    target: BaseModel, plan: list[tuple[list[_Step], Any] | None]
) -> None:
    """Put the planned local values on `target`. A change that cannot be
    applied (a path that leads nowhere, or a stored value that is not a model
    or a dict where the path goes through) is an `ApplyChangesError`."""
    for planned in plan:
        if planned is None:
            raise ApplyChangesError(
                "a local change names a path that is gone",
                hint="The stored document no longer has this field. Use refresh(merge_strategy=MergeStrategy.REMOTE) to take the stored values (local changes are lost), or drop that local change.",
            )
        steps, value = planned
        current: Any = target
        try:
            for is_key, key in steps[:-1]:
                current = current[key] if is_key else getattr(current, key)
            is_key, key = steps[-1]
            if is_key:
                current[key] = value
            else:
                setattr(current, key, value)
        except (KeyError, AttributeError, TypeError, ValueError) as error:
            raise ApplyChangesError(
                f"a local change cannot be applied: {error}",
                hint=_apply_hint(error),
            ) from error

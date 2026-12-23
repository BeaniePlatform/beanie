"""The reader of `Sensitive[T]` fields.

A model says that a field must not be shown by default by its type:

    class Customer(Document):
        email: Sensitive[str]

Every surface that shows data (the admin panel, the MCP server, the
introspection, exports) asks `sensitive_fields(Customer)` and gets the same
answer. The type itself is in `beanie._odm.fields.sensitive_value`. This
function reads annotations only: it works on a class without `init_beanie`.
"""

import dataclasses
import sys
import types
import typing
import weakref
from typing import (
    Annotated,
    Any,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

import typing_extensions
from pydantic import BaseModel, TypeAdapter

from beanie._odm.fields.encrypted import Encrypted
from beanie._odm.fields.link import BackLink, Link
from beanie._odm.fields.sensitive_value import (
    Sensitive,
    inner_type,
    is_sensitive,
)
from beanie._structure import is_structure, structure_fields
from beanie.exceptions import ModelError


@dataclasses.dataclass(frozen=True)
class Mark:
    """What `sensitive_fields` gives for a path: the type inside the field
    (`T` of `Sensitive[T]`, or the type under an `Encrypted` marker) and the
    `Encrypted` marker, or None for a plain `Sensitive[T]`. Only these two
    types mark a field."""

    inner: Any = Any
    marker: Encrypted | None = None


Marker = Mark


# The classes of a type alias (`type X = ...`, `TypeAliasType("X", ...)`). The
# one of typing exists from Python 3.12, and the one of typing_extensions is
# another class there.
_ALIAS_TYPES: tuple[type, ...] = tuple(
    {
        cls
        for cls in (
            getattr(typing, "TypeAliasType", None),
            getattr(typing_extensions, "TypeAliasType", None),
        )
        if cls is not None
    }
)

# The answer for a class whose annotations are all resolved: the model does
# not change after that.
_cache: "weakref.WeakKeyDictionary[type, dict[str, Marker]]" = (
    weakref.WeakKeyDictionary()
)


def _unwrap(annotation: Any) -> tuple[list[Marker], list[Any]]:
    """The markers found on `annotation` and the types to look into next:
    the inside of `Annotated`, the members of a union and the arguments of a
    generic (a list, a dict). A link is not looked into: its target is a
    document of another collection."""
    marks: list[Marker] = []
    inner: list[Any] = []
    if is_sensitive(annotation):
        # the whole field is hidden: what is inside it is not looked into
        return [Mark(inner_type(annotation))], []
    if isinstance(annotation, _ALIAS_TYPES):
        value = _alias_value(annotation)
        if value is not None:
            inner.append(value)
        return marks, inner
    origin = get_origin(annotation)
    if isinstance(origin, _ALIAS_TYPES):
        # a generic alias given its arguments: look into the value and into
        # the arguments
        value = _alias_value(origin)
        if value is not None:
            inner.append(value)
        inner.extend(get_args(annotation))
        return marks, inner
    if origin is Annotated:
        arguments = get_args(annotation)
        markers = [m for m in arguments[1:] if isinstance(m, Encrypted)]
        if len(markers) > 1:
            raise ModelError(
                "a field has more than one Encrypted marker",
                hint="A field has one kind of search and one algorithm: "
                "keep one Encrypted(...) in Annotated.",
            )
        for extra in arguments[1:]:
            if isinstance(extra, Encrypted):
                # `Annotated[str, Encrypted()]`: the field holds the value
                # class of the marker, hidden like a Sensitive field
                return [Mark(arguments[0], extra)], []
        inner.append(arguments[0])
    elif origin in (Union, types.UnionType) or (
        origin is not None and origin not in (Link, BackLink)
    ):
        inner.extend(get_args(annotation))
    return marks, inner


def _alias_value(alias: Any) -> Any:
    """What a type alias stands for, or None when it cannot be read. The
    value of an alias made with a text (`TypeAliasType("X", "list[X]")`) is
    a text: it is evaluated like an annotation in the module of the alias,
    with the alias itself known by its name."""
    value = alias.__value__
    if not isinstance(value, str):
        return value
    module = sys.modules.get(getattr(alias, "__module__", ""))

    def holder() -> None: ...

    holder.__annotations__ = {"value": value}
    try:
        return get_type_hints(
            holder,
            globalns=dict(vars(module)) if module else {},
            localns={alias.__name__: alias},
            include_extras=True,
        )["value"]
    except (NameError, TypeError, AttributeError):
        # a name that is not known yet: the alias is not looked into
        return None


def _marks_of(
    annotation: Any,
) -> tuple[list[Marker], list[type]]:
    """All markers on `annotation` and every class with fields inside it."""
    marks: list[Marker] = []
    models: list[type] = []
    pending = [annotation]
    seen: list[Any] = []
    while pending:
        current = pending.pop()
        origin = get_origin(current)
        alias = origin if isinstance(origin, _ALIAS_TYPES) else current
        if isinstance(alias, _ALIAS_TYPES):
            # an alias that holds itself has no end (also a generic one:
            # `Rec[int]` holds `Rec[T]`); the arguments are still looked into
            if any(alias is earlier for earlier in seen):
                if alias is not current:
                    pending.extend(get_args(current))
                continue
            seen.append(alias)
        if is_structure(current):
            models.append(current)
            continue
        found, inner = _unwrap(current)
        marks.extend(found)
        pending.extend(inner)
    return marks, models


def _walk(
    model: type,
    prefix: str,
    path: tuple[tuple[type, str], ...],
    found: dict[str, Marker],
    again: dict[str, str],
) -> bool:
    """Fill `found` with the sensitive paths of `model` (a pydantic model, a
    dataclass or a `TypedDict`), whose fields are named under `prefix`. `path`
    holds the classes above it with their prefixes. A field that holds one of
    them again goes to `again`, with the prefix of that class. Returns False
    when some annotation is not resolved yet (a forward reference)."""
    fields, complete = structure_fields(model)
    here = (*path, (model, prefix))
    for name, annotation in fields.items():
        marks, models = _marks_of(annotation)
        key = f"{prefix}{name}"
        if marks:
            found[key] = marks[0]
        for nested in models:
            if _is_document(nested):
                continue
            above = [place for place in here if place[0] is nested]
            if above:
                again[key] = above[0][1]
                continue
            complete = (
                _walk(nested, f"{key}.", here, found, again) and complete
            )
    return complete


def _is_document(model: type) -> bool:
    """A document is another collection: not part of this one."""
    from beanie.documents import Document

    return issubclass(model, Document)


def is_view(model: type) -> bool:
    """Whether `model` is a `View` subclass."""
    from beanie.documents import View

    return issubclass(model, View)


def sensitive_fields(model: type[BaseModel]) -> dict[str, Marker]:
    """The sensitive fields of `model`: path to the marker. A path is the
    field names as the model declares them, joined by dots through nested
    models (`"card.number"`). A marker on the field, inside `Optional`, a
    union, a list or a dict counts for that field. A nested model is looked
    into; a link and a nested document are not. The result is the same for
    every call and must not be changed.
    """
    cached = _cache.get(model)
    if cached is not None:
        return cached
    found: dict[str, Marker] = {}
    again: dict[str, str] = {}
    complete = _walk(model, "", (), found, again)
    # A model that holds itself has no end: the field that holds it is
    # sensitive as a whole when the model has a sensitive field.
    for key, prefix in again.items():
        inside = [
            mark
            for path, mark in found.items()
            if path.startswith(prefix) and path != key
        ]
        if inside:
            found[key] = inside[0]
    if complete:
        _cache[model] = found
    return found


def _stored_path(model: type, names: list[str]) -> str | None:
    """The path `names` of `model` as the database stores it: every name is
    replaced by the alias of its field, through nested models, lists and
    optionals. None when a name is not a field."""
    fields = getattr(model, "model_fields", None)
    info = fields.get(names[0]) if isinstance(fields, dict) else None
    if info is None:
        return None
    alias = info.alias if isinstance(info.alias, str) else None
    head = alias or names[0]
    if len(names) == 1:
        return head
    for nested in _marks_of(info.annotation)[1]:
        rest = _stored_path(nested, names[1:])
        if rest is not None:
            return f"{head}.{rest}"
    return None


def stored_sensitive_paths(model: type[BaseModel]) -> frozenset[str]:
    """The sensitive paths of `model` under the names the database stores
    (the aliases of the fields, also in nested models). A path that cannot be
    resolved is kept under its Python names."""
    out = set()
    for path in sensitive_fields(model):
        out.add(_stored_path(model, path.split(".")) or path)
        out.add(path)
    return frozenset(out)


# the adapter that wraps a value for one field of a class, made once
_adapters: "weakref.WeakKeyDictionary[type, dict[str, TypeAdapter[Any]]]" = (
    weakref.WeakKeyDictionary()
)


def wrapped_on_assignment(
    model: type[BaseModel], name: str, value: Any
) -> Any:
    """The value to store when `value` is assigned to the field `name` of an
    instance of `model`. A plain value for a field that is sensitive and lies
    directly in the model is validated as at creation, so it comes out wrapped
    in `Sensitive[T]`; a value that is already wrapped stays as it is. Any
    other field, and a sensitive field of a nested model, gives the value back
    unchanged: nested models are not covered. A value of the wrong type raises
    pydantic's `ValidationError`."""
    if isinstance(value, Sensitive) or name not in sensitive_fields(model):
        return value
    adapters = _adapters.setdefault(model, {})
    adapter = adapters.get(name)
    if adapter is None:
        adapter = adapters[name] = TypeAdapter(
            cast(Any, model.model_fields[name].rebuild_annotation())
        )
    return adapter.validate_python(value)

"""The description of the models for the field plan of beanie-core.

`describe(classes)` reads the fields of the model classes (and of every model
a field names, also an embedded one that init_beanie was not given) and gives
the plain description `beanie_core.FieldPlan` takes: for each class its fields
with the stored name and the shape of the value. The Rust plan never sees
pydantic.
"""

from __future__ import annotations

import collections.abc
import types
from collections.abc import Callable, Iterable
from typing import Annotated, Any, ForwardRef, Union, get_args, get_origin

from pydantic import AliasChoices, AliasPath, BaseModel

from beanie._odm import binding
from beanie._odm.fields.link import BackLink, Link
from beanie._odm.fields.sensitive_value import inner_type, is_sensitive
from beanie._odm.registry import DocsRegistry
from beanie._odm.stored_keys import StoredKey
from beanie._structure import holds_fields, structure_fields, written_fields
from beanie.exceptions import StateError, UsageError

_NONE = type(None)


def field_key(name: str, info: Any) -> str:
    """The key a model READS the field `name` from: the `validation_alias`
    when it is text, else the `alias`, else the name. It is the key of a
    model that only reads rows (a projection model, the decoder plan of a
    model). A `validation_alias` that is not text (`AliasChoices`,
    `AliasPath`) names no single key, so the `alias` or the name stands for
    it."""
    alias = info.validation_alias
    if isinstance(alias, str):
        return alias
    return info.alias or name


def validation_keys(alias: Any) -> list[str]:
    """The top level keys of a row that a `validation_alias` reads: a name,
    each choice of `AliasChoices`, the first step of an `AliasPath`."""
    if isinstance(alias, str):
        return [alias]
    if isinstance(alias, AliasChoices):
        return [
            key for choice in alias.choices for key in validation_keys(choice)
        ]
    if (
        isinstance(alias, AliasPath)
        and alias.path
        and isinstance(alias.path[0], str)
    ):
        return [alias.path[0]]
    return []


def read_keys_of_field(
    name: str, info: Any, by_name: bool = False
) -> list[str]:
    """Every top level key a model that only reads rows takes the field
    `name` from: all the names its `validation_alias` reads (every choice of
    `AliasChoices`, the first step of an `AliasPath`), else the key of
    `field_key`. With `by_name` (the model reads a field by its name too) the
    name is one of them. A projection must ask the server for all of them."""
    keys = validation_keys(info.validation_alias) or [field_key(name, info)]
    return [*keys, name] if by_name and name not in keys else keys


def stored_key(name: str, alias: str | None) -> str:
    """The key a Document STORES the field `name` under: the `alias`, else the
    name, the key `model_dump(by_alias=True)` writes (a `validation_alias`
    only says where a value is read from when the model is built, the dump
    does not write it). The description of a document for the field plan, the
    key of a link field and the projection of a document class use this one."""
    return alias or name


_UNIONS = (Union, types.UnionType)
_LISTS = (
    list,
    set,
    frozenset,
    collections.abc.Sequence,
    collections.abc.MutableSequence,
    collections.abc.Set,
    collections.abc.MutableSet,
    collections.abc.Collection,
    collections.abc.Iterable,
)
_MAPPINGS = (
    dict,
    collections.abc.Mapping,
    collections.abc.MutableMapping,
)

Shape = tuple[Any, ...]

PLAIN: Shape = ("plain",)
ANY: Shape = ("any",)


def class_key(model: type) -> str:
    """The key of a class in the plan: unique for a module and a name."""
    return f"{model.__module__}.{model.__qualname__}"


def _target(argument: Any) -> type | None:
    """The class that a `Link[...]` or a `BackLink[...]` points to."""
    try:
        found = DocsRegistry.evaluate_fr(argument)
    except UsageError:
        # an unknown name is reported by init_beanie itself
        return None
    return found if isinstance(found, type) else None


def shape_of(annotation: Any, found: Callable[[type], None]) -> Shape:
    """The shape of the value an annotation describes. `found` is told about
    every model class that the shape names."""
    if annotation is None or annotation is _NONE:
        return PLAIN
    if annotation is Any or annotation is object:
        return ANY
    if isinstance(annotation, (str, ForwardRef)):
        return PLAIN
    if is_sensitive(annotation):
        # `Sensitive[T]` changes how a value is shown, not what it holds
        return shape_of(inner_type(annotation), found)
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return shape_of(args[0], found)
    if origin in (Link, BackLink):
        target = _target(args[0]) if args else None
        if target is None:
            return PLAIN
        found(target)
        kind = "link" if origin is Link else "backlink"
        return (kind, class_key(target))
    if origin in _UNIONS:
        members = [arg for arg in args if arg is not _NONE]
        shapes = [shape_of(arg, found) for arg in members]
        if not shapes:
            return PLAIN
        if len(shapes) == 1:
            return shapes[0]
        if all(shape == PLAIN for shape in shapes):
            return PLAIN
        return ("union", shapes)
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return ("list", shape_of(args[0], found))
        return ANY
    if origin in _LISTS:
        return ("list", shape_of(args[0], found) if args else ANY)
    if origin in _MAPPINGS:
        return ("dict", shape_of(args[-1], found) if len(args) == 2 else ANY)
    if origin is not None:
        return PLAIN
    if annotation in _LISTS:
        return ("list", ANY)
    if annotation in _MAPPINGS:
        return ANY
    if holds_fields(annotation):
        found(annotation)
        return ("model", class_key(annotation))
    return PLAIN


def model_class_of(annotation: Any) -> type | None:
    """The model class a field annotation points to (through Optional, lists,
    dicts and links), or None."""
    classes: list[type] = []
    shape_of(annotation, classes.append)
    return next((c for c in classes if issubclass(c, BaseModel)), None)


def _meta(model: type) -> dict[str, str]:
    """The stored keys of the meta fields of a class (class id, revision id,
    deleted_at), for `beanie_state`."""
    group = getattr(model, "beanie_model", None)
    if group is None:
        return {}
    try:
        settings = group.settings
    except StateError:
        return {}
    keys = binding.keys_of(model)
    # a key that the settings name wins (a class that init_beanie has not set
    # up yet is read from its settings)
    return {
        "class_id": getattr(settings, "class_key", None)
        or keys[StoredKey.CLASS],
        "revision_id": getattr(settings, "revision_key", None)
        or keys[StoredKey.REVISION],
        "deleted_at": getattr(settings, "deleted_key", None)
        or keys[StoredKey.DELETED],
    }


def describe(classes: Iterable[type]) -> dict[str, dict[str, Any]]:
    """The description of `classes` and of every model they name."""
    out: dict[str, dict[str, Any]] = {}
    pending: list[type] = [c for c in classes if holds_fields(c)]
    while pending:
        model = pending.pop()
        key = class_key(model)
        if key in out:
            continue
        annotations, _ = structure_fields(model)
        fields: list[tuple[str, str, Shape]] = []
        for name, alias, _excluded in written_fields(model):
            fields.append(
                (
                    name,
                    stored_key(name, alias),
                    shape_of(annotations.get(name), pending.append),
                )
            )
        config = getattr(model, "model_config", None) or {}
        out[key] = {
            "name": model.__name__,
            "extra": config.get("extra") == "allow",
            "fields": fields,
            "meta": _meta(model),
        }
    return out

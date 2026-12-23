"""Helpers for `Sensitive[T]` fields: the marked paths of a model and
the index of the collections that hold such fields.

`Sensitive[T]` protects the objects of a model (see `docs/odm/sensitive.md`).
These helpers only describe where the marks are. Nothing here changes a dump,
a query or a pipeline.
"""

from collections.abc import Iterable
from typing import Annotated, Any, Literal, get_args, get_origin

from pydantic import BaseModel

from beanie._odm.fields.sensitive import is_view, sensitive_fields
from beanie._structure import is_structure, structure_fields

__all__ = [
    "SensitivityIndex",
    "hidden_paths",
    "holds_sensitive",
]


def _model_classes(annotation: Any) -> list[type[BaseModel]]:
    """The models found inside an annotation (union members, list items)."""
    if isinstance(annotation, type):
        return [annotation] if issubclass(annotation, BaseModel) else []
    found: list[type[BaseModel]] = []
    for part in get_args(annotation):
        found.extend(_model_classes(part))
    return found


def _names_of(model: type[BaseModel], path: str) -> set[str]:
    """Every dotted spelling of `path` that a stored document can use: each
    segment by its field name and by its alias."""
    head, _, rest = path.partition(".")
    info = model.model_fields.get(head)
    if info is None:
        return {path}
    heads = {head}
    for alias in (info.alias, info.validation_alias, info.serialization_alias):
        if isinstance(alias, str):
            heads.add(alias)
    if not rest:
        return heads
    tails: set[str] = set()
    for inner in _model_classes(info.annotation):
        tails |= _names_of(inner, rest)
    return {f"{name}.{tail}" for name in heads for tail in tails or {rest}}


def hidden_paths(model: type[BaseModel]) -> frozenset[str]:
    """The paths of the marked fields of `model` by every name a stored
    document can use (the name and the alias), dotted through nested models.
    A list adds no segment: `cards.number` reaches every card. Empty for a
    model with no marked field."""
    found: set[str] = set()
    for path in sensitive_fields(model):
        found |= _names_of(model, path)
    return frozenset(found)


_UNKNOWN = object()


def _edges(annotation: Any) -> list[Any]:
    """The models an annotation leads to: a nested model, the target of a
    `Link` or `BackLink`, whatever stands inside `Annotated`, a union, a list
    or a dict. A part that cannot be read (a forward reference that is not
    resolved) is `_UNKNOWN`."""
    from beanie._odm.fields.link import BackLink, Link
    from beanie._odm.fields.sensitive import (
        _ALIAS_TYPES,
        _alias_value,
    )
    from beanie._odm.fields.sensitive_value import is_sensitive

    found: list[Any] = []
    pending = [annotation]
    aliases: list[Any] = []
    while pending:
        current = pending.pop()
        if isinstance(current, str) or type(current).__name__ == "ForwardRef":
            found.append(_UNKNOWN)
            continue
        if is_sensitive(current):
            continue
        if isinstance(current, type):
            if is_structure(current):
                found.append(current)
            continue
        origin = get_origin(current)
        alias = origin if isinstance(origin, _ALIAS_TYPES) else current
        if isinstance(alias, _ALIAS_TYPES):
            # a type alias: what it stands for (a cycle of aliases ends)
            if not any(alias is earlier for earlier in aliases):
                aliases.append(alias)
                value = _alias_value(alias)
                if value is None:
                    found.append(_UNKNOWN)
                else:
                    pending.append(value)
            if alias is not current:
                pending.extend(get_args(current))
            continue
        if origin is Literal:
            continue
        if origin in (Link, BackLink):
            args = get_args(current)
            pending.extend(args[:1] if args else [])
            continue
        if origin is Annotated:
            pending.append(get_args(current)[0])
            continue
        pending.extend(get_args(current))
    return found


def _view_source(model: type[Any]) -> Any:
    """For a `View` subclass, return its declared source model class, or
    `_UNKNOWN` when the source is not a known model class (e.g. a string
    collection name or missing). Returns `None` for non-View classes."""
    if not is_view(model):
        return None
    source = getattr(getattr(model, "Settings", None), "source", None)
    if isinstance(source, type) and issubclass(source, BaseModel):
        return source
    return _UNKNOWN


def holds_sensitive(model: type[BaseModel]) -> bool:
    """Whether `model` holds sensitive data anywhere: a `Sensitive[T]` field of
    its own, of a nested model, of a model that a `Link` or `BackLink` points
    at, or of the source of a `View`, as deep as the links and views go. A
    cycle ends (every model is looked at once). A model or view source that
    cannot be read counts as sensitive: the safe answer."""
    seen: set[type[BaseModel]] = set()
    pending: list[Any] = [model]
    while pending:
        current = pending.pop()
        if current is _UNKNOWN:
            return True
        if current in seen:
            continue
        seen.add(current)
        if issubclass(current, BaseModel) and not getattr(
            current, "__pydantic_complete__", True
        ):
            current.model_rebuild(raise_errors=False)
        if sensitive_fields(current):
            return True
        source = _view_source(current)
        if source is not None:
            pending.append(source)
        for annotation in structure_fields(current)[0].values():
            pending.extend(_edges(annotation))
    return False


def _collection_of(model: type[BaseModel]) -> str:
    """The collection of a document class: the name it is set up with, else
    the one its `Settings` or its class name gives (a class that `init_beanie`
    has not seen yet)."""
    from beanie.exceptions import (
        CollectionNotInitializedError,
        ViewNotInitializedError,
    )

    group = getattr(model, "beanie_model", None)
    if group is not None:
        try:
            return str(group.collection_name)
        except (CollectionNotInitializedError, ViewNotInitializedError):
            pass
    declared = getattr(getattr(model, "Settings", None), "name", None)
    return str(declared) if declared else model.__name__


class SensitivityIndex:
    """Which collections hold sensitive data, for the models given. A
    collection that no model describes holds sensitive data (the safe
    answer). When several models share a collection it is sensitive if one of
    them is."""

    def __init__(self, answers: dict[str, bool]) -> None:
        self._answers = dict(answers)

    @classmethod
    def of(cls, models: Iterable[type[BaseModel]]) -> "SensitivityIndex":
        answers: dict[str, bool] = {}
        for model in models:
            name = _collection_of(model)
            answers[name] = answers.get(name, False) or holds_sensitive(model)
        return cls(answers)

    def holds_sensitive(self, collection: str) -> bool:
        return self._answers.get(collection, True)

    def non_sensitive(self) -> frozenset[str]:
        """The collections that no model of the index marks as sensitive:
        the ones the selector `$non_sensitive` reaches."""
        return frozenset(
            name
            for name, held in self._answers.items()
            # a name with a wildcard character would read as a pattern
            if not held and not set(name) & set("*?[]")
        )

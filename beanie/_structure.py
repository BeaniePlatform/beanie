"""What a class with fields is, and what its fields are (one place).

A pydantic model, a dataclass (pydantic's or the standard one) and a
`TypedDict` hold fields that other code looks into: the index check, the link
check and the reader of sensitive fields. This module imports only the
standard library, `typing_extensions` and pydantic, so a core module may use it.
"""

import dataclasses
from collections.abc import Mapping
from typing import Annotated, Any, get_type_hints

import typing_extensions
from pydantic import BaseModel


def is_structure(candidate: Any) -> bool:
    """A class whose fields are looked into: a pydantic model, a dataclass
    (pydantic's or the standard one) or a `TypedDict`."""
    return isinstance(candidate, type) and (
        issubclass(candidate, BaseModel)
        or dataclasses.is_dataclass(candidate)
        or typing_extensions.is_typeddict(candidate)
    )


def holds_fields(candidate: Any) -> bool:
    """A pydantic model or a dataclass (pydantic's or the standard one): the
    classes that are stored as a document of their fields."""
    return isinstance(candidate, type) and (
        issubclass(candidate, BaseModel) or dataclasses.is_dataclass(candidate)
    )


def structure_fields(model: type) -> tuple[dict[str, Any], bool]:
    """The fields of a class that is looked into, as name to annotation, and
    whether every annotation is resolved (False for a forward reference that
    is not known yet). A text in an annotation of a dataclass or a
    `TypedDict` is read with the module of the class; a field that cannot be
    read stays as it is written."""
    if issubclass(model, BaseModel):
        return (
            {
                # pydantic takes the extras out of the annotation: put them
                # back, the marker of an encrypted field is one of them
                name: Annotated[info.annotation, *info.metadata]
                if info.metadata
                else info.annotation
                for name, info in model.model_fields.items()
            },
            bool(getattr(model, "__pydantic_complete__", True)),
        )
    try:
        hints = get_type_hints(model, include_extras=True)
        complete = True
    except (NameError, TypeError, AttributeError):
        hints = dict(getattr(model, "__annotations__", {}))
        complete = False
    if dataclasses.is_dataclass(model):
        names = [field.name for field in dataclasses.fields(model)]
        hints = {name: hints[name] for name in names if name in hints}
    return hints, complete


def pydantic_fields(model: type) -> Mapping[str, Any]:
    """The pydantic field map of `model` (BaseModel or pydantic dataclass),
    or an empty dict for a plain dataclass. BaseModel exposes `model_fields`
    on every supported pydantic (2.7+); pydantic dataclasses carry
    `__pydantic_fields__`."""
    if isinstance(model, type) and issubclass(model, BaseModel):
        return model.model_fields
    fields = getattr(model, "__pydantic_fields__", None)
    return fields if isinstance(fields, Mapping) else {}


def written_fields(model: type) -> list[tuple[str, str | None, bool]]:
    """The fields of a model or a dataclass (pydantic's or the standard one)
    that the encoder and the query paths read, as (name, alias, excluded). The
    names of a dataclass are always its own `dataclasses.fields` (a standard
    dataclass that inherits from a pydantic one has fields that pydantic does
    not know); the alias and the exclude flag come from pydantic where it
    knows the field."""
    infos = pydantic_fields(model)
    names = (
        [field.name for field in dataclasses.fields(model)]
        if dataclasses.is_dataclass(model)
        else list(infos)
    )
    return [
        (
            name,
            getattr(infos.get(name), "alias", None),
            getattr(infos.get(name), "exclude", None) is True,
        )
        for name in names
    ]

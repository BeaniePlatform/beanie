"""The `$jsonSchema` validator of a collection, written from its model classes.

`collection_validator(classes)` is a pure function: it reads the pydantic
fields of the classes and the stored form of each value (the alias is the
stored name, `Decimal` is `Decimal128`, a `date` is a datetime, a `UUID` and
`bytes` are binary, a `Link` is a reference object, the service keys have the
names the class stores them under). It gives `None` when a class of the
collection has a field whose type it cannot translate: such a collection is
left without a validator and no error is raised.
"""

from __future__ import annotations

import contextlib
import datetime
import decimal
import enum
import ipaddress
import pathlib
import types
import typing
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal, Union, cast, get_args, get_origin

import bson
import pydantic_core
from pydantic import AnyUrl, BaseModel, RootModel

from beanie._odm import binding, process_state
from beanie._odm.fields import PydanticObjectId
from beanie._odm.fields.link import BackLink, Link
from beanie._odm.fields.sensitive_value import inner_type, is_sensitive
from beanie._odm.stored_keys import StoredKey, _resolve_key
from beanie._odm.utils.field_shapes import stored_key
from beanie._odm.utils.init.class_setup import read_settings
from beanie.exceptions import BeanieError

_NONE = type(None)
_UNIONS = (Union, types.UnionType)
_ARRAYS = (list, set, frozenset, Sequence, deque)
_OBJECTS = (dict, Mapping)

_SCALARS: dict[type, dict[str, Any]] = {
    str: {"bsonType": "string"},
    bool: {"bsonType": "bool"},
    int: {"bsonType": ["int", "long"]},
    float: {"bsonType": ["double", "int", "long"]},
    decimal.Decimal: {"bsonType": "decimal"},
    # a date is stored as a datetime
    datetime.datetime: {"bsonType": "date"},
    datetime.date: {"bsonType": "date"},
    datetime.time: {"bsonType": "string"},
    datetime.timedelta: {"bsonType": ["double", "int", "long"]},
    uuid.UUID: {"bsonType": "binData"},
    bytes: {"bsonType": "binData"},
    bson.ObjectId: {"bsonType": "objectId"},
    PydanticObjectId: {"bsonType": "objectId"},
    dict: {"bsonType": "object"},
    Mapping: {"bsonType": "object"},
    # stored as their text
    pathlib.PurePath: {"bsonType": "string"},
    pydantic_core.Url: {"bsonType": "string"},
    AnyUrl: {"bsonType": "string"},
    ipaddress.IPv4Address: {"bsonType": "string"},
    ipaddress.IPv6Address: {"bsonType": "string"},
}
_NULL = {"bsonType": "null"}


class _UntranslatableError(BeanieError):
    """A type the translator does not know. Inside the translator only: it
    never leaves `collection_validator`."""


# the embedded models being described, to stop at a model that holds itself
_OPEN: list[type] = []
process_state.register("beanie/_odm/utils/init/schema.py:_OPEN", _OPEN.clear)


def _type_schema(annotation: Any, keep_nulls: bool = True) -> dict[str, Any]:
    if annotation is Any or annotation is object:
        return {}
    if annotation is None or annotation is _NONE:
        return _NULL
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return _type_schema(args[0], keep_nulls)
    if isinstance(annotation, typing.NewType):
        # stored as the type it is made of
        return _type_schema(annotation.__supertype__, keep_nulls)
    if origin is Link:
        return {"bsonType": "object"}
    if origin in _UNIONS:
        return {"anyOf": [_type_schema(arg, keep_nulls) for arg in args]}
    if origin is Literal:
        return {
            "enum": [
                arg.value if isinstance(arg, enum.Enum) else arg
                for arg in args
            ]
        }
    if is_sensitive(annotation):
        # a Sensitive value is stored as the value inside it
        inner = inner_type(annotation)
        return {} if inner is Any else _type_schema(inner, keep_nulls)
    if origin in _ARRAYS:
        items = _type_schema(args[0], keep_nulls) if args else {}
        return {"bsonType": "array", "items": items}
    if origin in _OBJECTS:
        schema: dict[str, Any] = {"bsonType": "object"}
        if len(args) == 2:
            # the keys are text in the database; the values are checked so
            # that a dict of int rejects a text value that could not be read
            # back
            with contextlib.suppress(_UntranslatableError):
                values = _type_schema(args[1], keep_nulls)
                if values:
                    schema["additionalProperties"] = values
        return schema
    if origin is not None:
        raise _UntranslatableError
    if annotation in _ARRAYS:
        return {"bsonType": "array"}
    if isinstance(annotation, type):
        if issubclass(annotation, enum.Flag):
            # a combination of members is a value too (READ | WRITE is 3),
            # so the schema takes the whole number, not the members
            return {"bsonType": ["int", "long"]}
        if issubclass(annotation, enum.Enum):
            return {"enum": [member.value for member in annotation]}
        for base in annotation.__mro__:
            if base in _SCALARS:
                # a subclass of a plain type is stored as the plain type
                return dict(_SCALARS[base])
        if issubclass(annotation, RootModel):
            # a root model is stored as its root value
            return _type_schema(
                annotation.model_fields["root"].annotation, keep_nulls
            )
        if _is_embedded(annotation):
            return _object_schema(
                cast(type[BaseModel], annotation), keep_nulls
            )
    raise _UntranslatableError


def _is_embedded(annotation: type) -> bool:
    from beanie.documents import Document

    return issubclass(annotation, BaseModel) and not issubclass(
        annotation, Document
    )


def _takes_null(schema: dict[str, Any]) -> bool:
    return (
        schema == {}
        or schema == _NULL
        or None in schema.get("enum", [])
        or any(_takes_null(part) for part in schema.get("anyOf", []))
    )


def _fields(
    cls: type[BaseModel], keep_nulls: bool = True
) -> tuple[dict[str, Any], list[str]]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for name, info in cls.model_fields.items():
        if info.exclude:
            # the id and the revision are described by the service keys
            continue
        origin = get_origin(info.annotation)
        if origin is BackLink or (
            isinstance(info.annotation, type)
            and issubclass(info.annotation, BackLink)
        ):
            continue
        key = stored_key(name, info.alias)
        properties[key] = _type_schema(info.annotation, keep_nulls)
        # with keep_nulls off a field that is None is not written at all
        if info.is_required() and (
            keep_nulls or not _takes_null(properties[key])
        ):
            required.append(key)
    return properties, required


def _object_schema(
    cls: type[BaseModel], keep_nulls: bool = True
) -> dict[str, Any]:
    if cls in _OPEN:
        raise _UntranslatableError
    _OPEN.append(cls)
    try:
        properties, required = _fields(cls, keep_nulls)
    finally:
        _OPEN.pop()
    schema: dict[str, Any] = {"bsonType": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _settings_of(cls: type) -> Any:
    """The settings of a class that init set up, else the ones it declares
    now (so the translator needs no database)."""
    if binding.bound(cls) is not None:
        return cls.beanie_model.settings  # type: ignore[attr-defined]
    return read_settings(cls, False)  # type: ignore[arg-type]


def _key(settings: Any, key: StoredKey) -> str:
    declared = getattr(settings, f"{key.value}_key")
    return _resolve_key(key, declared, settings.v2_compatibility)


def _document_schema(cls: type) -> dict[str, Any]:
    settings = _settings_of(cls)
    schema = _object_schema(cls, bool(settings.keep_nulls))
    properties = schema["properties"]
    # the id is the key `_id`: the server adds it, the schema leaves it out
    properties.pop("_id", None)
    if "_id" in schema.get("required", []):
        schema["required"].remove("_id")
        if not schema["required"]:
            del schema["required"]
    if settings.use_revision:
        properties[_key(settings, StoredKey.REVISION)] = {
            "bsonType": "binData"
        }
    if settings.use_soft_delete:
        properties[_key(settings, StoredKey.DELETED)] = {
            "anyOf": [{"bsonType": "date"}, _NULL]
        }
    return schema


def collection_validator(
    classes: Sequence[type],
) -> dict[str, Any] | None:
    """The validator of the collection that `classes` (the classes of one
    collection, a root and its children) share, or `None` when a class has a
    type that does not translate. One class gives its schema; several give
    `anyOf` of their schemas, so a row that fits any of them passes."""
    try:
        schemas = [_document_schema(cls) for cls in classes]
    except _UntranslatableError:
        return None
    if not schemas:
        return None
    body = schemas[0] if len(schemas) == 1 else {"anyOf": schemas}
    return {"$jsonSchema": body}

"""
The intermediate representation (IR) of a database schema.

The IR is plain, frozen data. It describes what is in the database in BSON
terms (not Python terms), so every target (runtime classes, source code,
JSON Schema, drift reports) reads the same thing. Nothing here talks to
MongoDB or to Pydantic.

Invariants, enforced in `__post_init__`, so equal schemas are always equal
objects and always serialise to identical text:

- type alternatives are de-duplicated and sorted,
- fields, indexes and collections are sorted by name and names are unique,
- values that are open-ended JSON (validators, options, partial filters) are
  stored as canonical JSON text, which keeps every node hashable.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise
from typing import Any, Literal, cast, get_args

from beanie.exceptions import IRError

IR_VERSION = 1

Source = Literal["model", "validator", "inferred"]
CollectionKind = Literal[
    "collection",
    "view",
    "timeseries",
    "capped",
    "gridfs_files",
    "gridfs_chunks",
]

JsonScalar = str | int | float | bool | None


class BsonType(StrEnum):
    """Canonical BSON type names used in the schema IR."""

    BOOL = "bool"
    LONG = "long"
    INT = "int"
    DOUBLE = "double"
    JAVASCRIPT = "javascript"
    STRING = "string"
    OBJECT_ID = "objectId"
    DATE = "date"
    DECIMAL = "decimal"
    BIN_DATA = "binData"
    REGEX = "regex"
    TIMESTAMP = "timestamp"
    MIN_KEY = "minKey"
    MAX_KEY = "maxKey"
    DB_POINTER = "dbPointer"
    NULL = "null"


_BSON_TYPES_BY_VALUE: dict[str, BsonType] = {
    member.value: member for member in BsonType
}

_SOURCES: tuple[str, ...] = get_args(Source)
_KINDS: tuple[str, ...] = get_args(CollectionKind)


def canonical_json(value: Any) -> str:
    """Stable, compact JSON text: sorted keys, no whitespace."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def _check_choice(value: str, allowed: tuple[str, ...], label: str) -> None:
    if value not in allowed:
        raise IRError(
            f"invalid {label} {value!r}, expected one of {list(allowed)}",
            hint="Use one of the listed values.",
        )


def parse_source(value: str) -> Source:
    """Validate a string read from outside and narrow it to `Source`."""
    _check_choice(value, _SOURCES, "source")
    return cast("Source", value)


def parse_kind(value: str) -> CollectionKind:
    """Validate a string read from outside and narrow it to `CollectionKind`."""
    _check_choice(value, _KINDS, "kind")
    return cast("CollectionKind", value)


def _set(obj: object, name: str, value: object) -> None:
    # Frozen dataclasses cannot assign normally; `__post_init__` is the one
    # place allowed to canonicalise the value it was built with.
    object.__setattr__(obj, name, value)


def normalize_types(types: Iterable[TypeRef]) -> tuple[TypeRef, ...]:
    """De-duplicate and sort type alternatives into a canonical order."""
    return tuple(sorted(set(types), key=repr))


@dataclass(frozen=True, slots=True)
class Scalar:
    """A leaf BSON type such as `string`, `int` or `binData` (with subtype)."""

    bson_type: str
    subtype: int | None = None

    def __post_init__(self) -> None:
        known = _BSON_TYPES_BY_VALUE.get(self.bson_type)
        if known is not None and type(self.bson_type) is not BsonType:
            _set(self, "bson_type", known)


@dataclass(frozen=True, slots=True)
class AnyType:
    """Anything: used past depth/width limits and for exotic BSON types."""


@dataclass(frozen=True, slots=True)
class EnumType:
    """A string field that looks like an enumeration."""

    values: tuple[str, ...]

    def __post_init__(self) -> None:
        _set(self, "values", tuple(sorted(set(self.values))))


@dataclass(frozen=True, slots=True)
class ArrayType:
    """An array and the union of its element types."""

    items: tuple[TypeRef, ...] = ()

    def __post_init__(self) -> None:
        _set(self, "items", normalize_types(self.items))


@dataclass(frozen=True, slots=True)
class DynamicKeys:
    """Marks an object that is really a map with many varying keys."""

    key_pattern: str | None = None
    value_types: tuple[TypeRef, ...] = ()

    def __post_init__(self) -> None:
        _set(self, "value_types", normalize_types(self.value_types))


@dataclass(frozen=True, slots=True)
class Constraints:
    """Value constraints, normally coming from a `$jsonSchema` validator."""

    minimum: int | float | None = None
    maximum: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None
    enum: tuple[JsonScalar, ...] | None = None
    raw: str | None = None  # canonical JSON of keywords the IR cannot express


@dataclass(frozen=True, slots=True)
class Hints:
    """Guesses derived from data. Never authoritative."""

    enum_values: tuple[str, ...] | None = None
    ref_collection: str | None = None
    format: str | None = None
    sensitive: bool = False
    # classes of one collection that have this field (inheritance);
    # None means every class has it
    classes: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class FieldSchema:
    """One key of an object: its type alternatives and how often it occurs."""

    name: str
    types: tuple[TypeRef, ...]
    presence: float = 1.0
    required: bool = False
    nullable: bool = False
    source: Source = "inferred"
    constraints: Constraints = Constraints()
    hints: Hints = Hints()

    def __post_init__(self) -> None:
        if not 0.0 <= self.presence <= 1.0:
            raise IRError(
                f"field {self.name!r}: presence must be between 0 and 1, "
                f"got {self.presence}",
                hint="Give presence as a number from 0 to 1, for example `0.8`.",
            )
        _check_choice(self.source, _SOURCES, "source")
        _set(self, "types", normalize_types(self.types))


@dataclass(frozen=True, slots=True)
class ObjectType:
    """
    An embedded document: named fields, or a map when `dynamic_keys` is set.
    A validator can give both (fields and typed other keys); the classes made
    from it keep the named fields only, and the reader of the validator notes
    that the type of the other keys is not kept.
    """

    fields: tuple[FieldSchema, ...] = ()
    dynamic_keys: DynamicKeys | None = None

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.fields, key=lambda f: f.name))
        for left, right in pairwise(ordered):
            if left.name == right.name:
                raise IRError(
                    f"duplicate field name {left.name!r}",
                    hint="Give each field of a collection one name.",
                )
        _set(self, "fields", ordered)

    def field(self, name: str) -> FieldSchema | None:
        for candidate in self.fields:
            if candidate.name == name:
                return candidate
        return None


TypeRef = Scalar | AnyType | EnumType | ArrayType | ObjectType


def objects_in(
    types: Iterable[TypeRef], *, dynamic: bool = True
) -> Iterator[ObjectType]:
    """The objects among `types`, also those inside arrays (to any depth).
    `dynamic=False` leaves out the maps (objects with `dynamic_keys`)."""
    for kind in types:
        if isinstance(kind, ObjectType):
            if dynamic or kind.dynamic_keys is None:
                yield kind
        elif isinstance(kind, ArrayType):
            yield from objects_in(kind.items, dynamic=dynamic)


@dataclass(frozen=True, slots=True)
class IndexSpec:
    name: str
    keys: tuple[tuple[str, str | int], ...]
    unique: bool = False
    sparse: bool = False
    expire_after_seconds: int | None = None
    partial_filter: str | None = None  # canonical JSON
    collation: str | None = None  # canonical JSON
    # other options (weights, hidden, wildcardProjection, ...), canonical JSON
    options: str | None = None


@dataclass(frozen=True, slots=True)
class SearchIndexSpec:
    """An Atlas Search or Vector Search index. Reported, never managed."""

    name: str
    type: str
    definition: str  # canonical JSON


@dataclass(frozen=True, slots=True)
class SampleStats:
    sampled: int
    estimated_total: int | None
    strategy: str
    seed: int | None = None


@dataclass(frozen=True, slots=True)
class DiscriminatorHint:
    field: str
    values: tuple[str, ...]

    def __post_init__(self) -> None:
        _set(self, "values", tuple(sorted(set(self.values))))


@dataclass(frozen=True, slots=True)
class ServerInfo:
    version: str
    is_atlas: bool
    topology: str


@dataclass(frozen=True, slots=True)
class CollectionSchema:
    name: str
    kind: CollectionKind
    source: Source
    id_type: tuple[TypeRef, ...]
    root: ObjectType
    indexes: tuple[IndexSpec, ...] = ()
    search_indexes: tuple[SearchIndexSpec, ...] = ()
    validator: str | None = None  # canonical JSON of the $jsonSchema validator
    options: str | None = None  # canonical JSON of collection options
    stats: SampleStats | None = None
    discriminator: DiscriminatorHint | None = None
    view_of: str | None = None
    notes: tuple[str, ...] = ()
    error: str | None = None

    def __post_init__(self) -> None:
        _check_choice(self.kind, _KINDS, "kind")
        _check_choice(self.source, _SOURCES, "source")
        _set(self, "id_type", normalize_types(self.id_type))
        _set(
            self, "indexes", tuple(sorted(self.indexes, key=lambda i: i.name))
        )
        _set(
            self,
            "search_indexes",
            tuple(sorted(self.search_indexes, key=lambda i: i.name)),
        )


@dataclass(frozen=True, slots=True)
class DatabaseSchema:
    database: str
    generated_at: str  # ISO 8601, UTC
    server: ServerInfo
    collections: tuple[CollectionSchema, ...] = ()
    ir_version: int = IR_VERSION

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.collections, key=lambda c: c.name))
        for left, right in pairwise(ordered):
            if left.name == right.name:
                raise IRError(
                    f"duplicate collection name {left.name!r}",
                    hint="Give each collection of a schema one name.",
                )
        _set(self, "collections", ordered)

    def collection(self, name: str) -> CollectionSchema | None:
        for candidate in self.collections:
            if candidate.name == name:
                return candidate
        return None

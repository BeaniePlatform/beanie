"""
Deciding what the types of a collection are, once.

The runtime model builder (`builder.py`) and the source printer
(`codegen.py`) both turn the IR into Python types, and every rule that is
not about how to write the result is the same for both: an enum is only a
real enum when asked for and when the field is not sensitive, a `dict` for
objects with free-form keys, one nested class for equal object shapes, the
names of nested classes and enums, which field is optional. Those decisions
are made here, in one walk, and handed over as a small tree. The two
consumers only decide how to express the tree (a class object or a line of
text), so a change of a rule is made in one place.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from beanie._codec.types import ANNOTATION_NAMES
from beanie._odm.custom_types import DecimalAnnotation
from beanie._odm.custom_types.bson.binary import BsonBinary
from beanie._odm.fields import PydanticObjectId
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    BsonType,
    CollectionSchema,
    EnumType,
    FieldSchema,
    ObjectType,
    Scalar,
    TypeRef,
)
from beanie.platform.introspection._naming import (
    FieldName,
    assign_field_names,
    class_name,
    enum_member_names,
)


@dataclass(frozen=True, slots=True)
class ScalarSpec:
    """One BSON scalar mapped to its runtime type, source text, and imports."""

    runtime_type: Any
    source_members: tuple[str, ...]
    imports: tuple[tuple[str, str, str], ...] = ()


_SCALAR_RUNTIME: dict[str, Any] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "PydanticObjectId": PydanticObjectId,
    "DecimalAnnotation": DecimalAnnotation,
}

_SCALAR_IMPORTS: dict[str, tuple[tuple[str, str, str], ...]] = {
    BsonType.OBJECT_ID: (("from", "beanie.fields", "PydanticObjectId"),),
    BsonType.DECIMAL: (("from", "beanie.fields", "DecimalAnnotation"),),
}

_PLAIN_SCALARS: dict[str, ScalarSpec] = {
    kind: ScalarSpec(
        runtime_type=_SCALAR_RUNTIME[name],
        source_members=(name,),
        imports=_SCALAR_IMPORTS.get(kind, ()),
    )
    for kind, name in ANNOTATION_NAMES.items()
} | {
    BsonType.DATE: ScalarSpec(
        runtime_type=datetime.datetime,
        source_members=("_datetime.datetime",),
        imports=(("import", "datetime", "_datetime"),),
    ),
    BsonType.NULL: ScalarSpec(
        runtime_type=type(None), source_members=("None",)
    ),
}

_BINARY_BYTES = ScalarSpec(runtime_type=bytes, source_members=("bytes",))
_BINARY_UUID = ScalarSpec(
    runtime_type=uuid.UUID | BsonBinary,
    source_members=("_uuid.UUID", "BsonBinary"),
    imports=(
        ("from", "beanie.fields", "BsonBinary"),
        ("import", "uuid", "_uuid"),
    ),
)
# `_id` cannot be a union (`init_beanie` requires a single concrete type).
_BINARY_UUID_ID = ScalarSpec(
    runtime_type=uuid.UUID,
    source_members=("_uuid.UUID",),
    imports=(("import", "uuid", "_uuid"),),
)
_BINARY_OTHER = ScalarSpec(
    runtime_type=BsonBinary,
    source_members=("BsonBinary",),
    imports=(("from", "beanie.fields", "BsonBinary"),),
)
_ANY_SCALAR = ScalarSpec(
    runtime_type=Any,
    source_members=("Any",),
    imports=(("from", "typing", "Any"),),
)


def scalar_spec(scalar: Scalar, *, for_id: bool = False) -> ScalarSpec:
    """The single BSON-to-Python scalar mapping used by builder and codegen."""
    if scalar.bson_type == BsonType.BIN_DATA:
        if scalar.subtype == 0:
            return _BINARY_BYTES
        if scalar.subtype == 4:
            return _BINARY_UUID_ID if for_id else _BINARY_UUID
        return _BINARY_OTHER
    return _PLAIN_SCALARS.get(scalar.bson_type, _ANY_SCALAR)


@dataclass(frozen=True, slots=True)
class Plain:
    """A leaf BSON type: a string, a number, a date, an id, binary, null."""

    scalar: Scalar


@dataclass(frozen=True, slots=True)
class Reference:
    """A link to a document of the class `target`."""

    target: str


@dataclass(frozen=True, slots=True)
class Unknown:
    """Anything: nothing is known about the value."""


@dataclass(frozen=True, slots=True)
class Listing:
    """A list whose items may be any of `items`."""

    items: tuple[Resolved, ...]


@dataclass(frozen=True, slots=True)
class Dictionary:
    """Free-form keys (strings) with values of any of `values`."""

    values: tuple[Resolved, ...]


@dataclass(frozen=True, slots=True)
class Choice:
    """A string enum named `name`; `members` are (member name, value)."""

    name: str
    members: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class Member:
    """One field of a shape: its schema, Python name and resolved types."""

    field: FieldSchema
    name: FieldName
    types: tuple[Resolved, ...]
    optional: bool  # may be None: not always there, or null in the data


@dataclass(frozen=True, slots=True)
class Shape:
    """A nested object that becomes a class named `name`."""

    name: str
    members: tuple[Member, ...]


Resolved = Plain | Reference | Unknown | Listing | Dictionary | Choice | Shape


@dataclass(frozen=True, slots=True)
class Root:
    """A collection: the type of `_id` when it is not an ObjectId, and fields."""

    name: str
    id_types: tuple[Resolved, ...] | None
    members: tuple[Member, ...]


def only_strings(types: Iterable[TypeRef]) -> bool:
    found = list(types)
    return bool(found) and all(
        isinstance(t, Scalar) and t.bson_type == "string" for t in found
    )


class Resolver:
    """
    Walks the IR of the collections it is asked about.

    `taken` holds the names that nested classes and enums may not use; the
    resolver adds every name it hands out. `reserved_fields` are names that
    a field may not have (they are renamed and given an alias).
    `links` maps a collection name to the class generated for it: a field
    that points to such a collection becomes a link to that class.
    """

    def __init__(
        self,
        enums: bool,
        taken: set[str],
        reserved_fields: Collection[str] = (),
        links: Mapping[str, str] | None = None,
    ) -> None:
        self.enums = enums
        self.links = links or {}
        self.taken = taken
        self.reserved_fields = reserved_fields
        self._shapes: dict[tuple[ObjectType, bool], Shape] = {}

    def unique(self, wanted: str) -> str:
        name, counter = wanted, 2
        while name in self.taken:
            name = f"{wanted}{counter}"
            counter += 1
        self.taken.add(name)
        return name

    # ----------------------------------------------------------------- walk

    def root(self, collection: CollectionSchema, name: str) -> Root:
        """The types of a collection. `_id` is named only when it differs."""
        id_types = None
        if collection.id_type and collection.id_type != (Scalar("objectId"),):
            id_types = self.types(collection.id_type, name, "id", False)
        members = self.members(name, collection.root.fields, False)
        return Root(name, id_types, members)

    def types(
        self, nodes: Iterable[TypeRef], owner: str, key: str, sensitive: bool
    ) -> tuple[Resolved, ...]:
        return tuple(self.single(n, owner, key, sensitive) for n in nodes)

    def single(
        self, node: TypeRef, owner: str, key: str, sensitive: bool
    ) -> Resolved:
        if isinstance(node, Scalar):
            return Plain(node)
        if isinstance(node, AnyType):
            return Unknown()
        if isinstance(node, EnumType):
            if self.enums and not sensitive:
                return self.choice(node.values, owner, key)
            return Plain(Scalar("string"))
        if isinstance(node, ArrayType):
            return Listing(self.types(node.items, owner, key, sensitive))
        return self.shape(node, owner, key, sensitive)

    def choice(self, values: Sequence[str], owner: str, key: str) -> Choice:
        members = tuple(
            (member, value)
            for value, member in enum_member_names(values).items()
        )
        return Choice(self.unique(f"{owner}{class_name(key)}"), members)

    def shape(
        self, node: ObjectType, owner: str, key: str, sensitive: bool
    ) -> Resolved:
        dynamic = node.dynamic_keys
        if dynamic is not None and not node.fields:
            return Dictionary(
                self.types(dynamic.value_types, owner, key, sensitive)
            )
        known = self._shapes.get((node, sensitive))
        if known is not None:
            return known
        name = self.unique(f"{owner}{class_name(key)}")
        shape = Shape(name, self.members(name, node.fields, sensitive))
        self._shapes[node, sensitive] = shape
        return shape

    def linked(self, node: Resolved, target: str) -> Resolved:
        """Links in place of the pointers a field is made of."""
        if (
            isinstance(node, Plain)
            and node.scalar.bson_type == BsonType.DB_POINTER
        ):
            return Reference(target)
        if isinstance(node, Listing):
            return Listing(tuple(self.linked(t, target) for t in node.items))
        return node

    def members(
        self, owner: str, fields: Sequence[FieldSchema], sensitive: bool
    ) -> tuple[Member, ...]:
        """
        The members of a shape, in the order of the IR. The names of nested
        classes are handed out required fields first, then by name, so the
        same schema always gets the same names.
        """
        names = assign_field_names(
            (f.name for f in fields), reserved=self.reserved_fields
        )
        resolved: dict[str, Member] = {}
        for schema_field in sorted(
            fields, key=lambda f: (not f.required, f.name)
        ):
            hidden = sensitive or schema_field.hints.sensitive
            types = self.types(
                schema_field.types, owner, schema_field.name, hidden
            )
            target = self.links.get(schema_field.hints.ref_collection or "")
            if target is not None:
                types = tuple(self.linked(t, target) for t in types)
            enum_values = schema_field.hints.enum_values
            if (
                self.enums
                and enum_values
                and not hidden
                and only_strings(schema_field.types)
            ):
                types = (self.choice(enum_values, owner, schema_field.name),)
            resolved[schema_field.name] = Member(
                schema_field,
                names[schema_field.name],
                types,
                schema_field.nullable or not schema_field.required,
            )
        return tuple(resolved[f.name] for f in fields)

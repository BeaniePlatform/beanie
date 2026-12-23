"""
A compact, readable view of a collection's schema.

The full intermediate representation is exact but verbose. A model needs the
field paths, the types, how often each field is present and the few hints
that change how it should query (sensitive, enum values, references).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from beanie.platform.introspection._ir import (
    ArrayType,
    CollectionSchema,
    EnumType,
    ObjectType,
    Scalar,
    TypeRef,
    objects_in,
)

MAX_DEPTH = 4
MAX_FIELDS = 200


def type_name(kind: TypeRef) -> str:
    if isinstance(kind, Scalar):
        return kind.bson_type
    if isinstance(kind, EnumType):
        return "enum(" + "|".join(kind.values) + ")"
    if isinstance(kind, ArrayType):
        inner = ",".join(type_name(item) for item in kind.items) or "any"
        return f"array<{inner}>"
    if isinstance(kind, ObjectType):
        if kind.dynamic_keys is not None:
            values = ",".join(
                type_name(v) for v in kind.dynamic_keys.value_types
            )
            return f"map<{values or 'any'}>"
        return "object"
    return "any"  # AnyType


def _walk(
    node: ObjectType,
    prefix: str,
    depth: int,
    out: list[dict[str, Any]],
    sees: Callable[[str], bool],
) -> bool:
    """Add the fields of `node`; True when a field was left out because the
    list is full."""
    for field in node.fields:
        if len(out) >= MAX_FIELDS:
            return True
        path = f"{prefix}.{field.name}" if prefix else field.name
        entry: dict[str, Any] = {
            "path": path,
            "types": [type_name(kind) for kind in field.types],
            "presence": round(field.presence, 3),
        }
        if field.hints.sensitive:
            # a description only: the field is marked Sensitive[T] in the
            # model, its values are returned like any other
            entry["sensitive"] = True
        if field.required:
            entry["required"] = True
        if field.nullable:
            entry["nullable"] = True
        if field.hints.enum_values:
            entry["values"] = list(field.hints.enum_values)
        if field.hints.ref_collection and sees(field.hints.ref_collection):
            entry["refers_to"] = field.hints.ref_collection
        if field.hints.format:
            entry["format"] = field.hints.format
        if field.constraints.enum:
            entry["allowed"] = list(field.constraints.enum)
        out.append(entry)
        if depth < MAX_DEPTH:
            for inner in objects_in(field.types, dynamic=False):
                if _walk(inner, path, depth + 1, out, sees):
                    return True
    return False


def summarize(
    schema: CollectionSchema,
    sees: Callable[[str], bool] = lambda collection: True,
) -> dict[str, Any]:
    """
    The compact view. `sees(collection)` says whether a collection may be
    named; a collection the caller may not see is left out of the references.
    A field marked Sensitive[T] carries `sensitive: true` and is described
    like any other.
    """
    fields: list[dict[str, Any]] = []
    cut = _walk(schema.root, "", 1, fields, sees)
    summary: dict[str, Any] = {
        "kind": schema.kind,
        "source": schema.source,
        "id_type": [type_name(kind) for kind in schema.id_type],
        "fields": fields,
        "indexes": [
            {
                "name": index.name,
                "keys": [
                    f"{name}:{direction}" for name, direction in index.keys
                ],
                "unique": index.unique,
            }
            for index in schema.indexes
        ],
        "notes": list(schema.notes),
    }
    if cut:
        summary["notes"].append(
            f"only the first {MAX_FIELDS} fields are shown"
        )
    if schema.discriminator is not None:
        summary["discriminator"] = {
            "field": schema.discriminator.field,
            "values": list(schema.discriminator.values),
        }
    if schema.view_of and sees(schema.view_of):
        summary["view_of"] = schema.view_of
    return summary

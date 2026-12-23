"""
Turning a collection's `$jsonSchema` validator into IR.

A validator is authoritative for what it declares, so every field coming from
here is marked `source="validator"`. Keywords the IR cannot express are kept
verbatim in `Constraints.raw` and reported in the notes, never dropped.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from beanie._codec.types import BSON_KINDS, NUMBER_KINDS
from beanie.exceptions import IntrospectionError
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    BsonType,
    Constraints,
    DynamicKeys,
    FieldSchema,
    JsonScalar,
    ObjectType,
    Scalar,
    TypeRef,
    canonical_json,
)

# JSON Schema `type` names -> BSON type names (some expand to several)
_JSON_TYPES: dict[str, tuple[str, ...]] = {
    "string": ("string",),
    "boolean": ("bool",),
    "integer": ("int", "long"),
    "number": NUMBER_KINDS,
}

_BSON_TYPES: dict[str, tuple[str, ...]] = {
    kind: (kind,) for kind in BSON_KINDS
} | {"number": NUMBER_KINDS}

# keywords the converter turns into IR
_HANDLED = frozenset(
    {
        "bsonType",
        "type",
        "properties",
        "required",
        "items",
        "anyOf",
        "oneOf",
        "additionalProperties",
        "patternProperties",
        "enum",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
    }
)
# keywords with no effect on the shape of the data
_IGNORED = frozenset({"title", "description", "$comment", "$schema", "$id"})
_CONSTRAINT_KEYWORDS = frozenset(
    {"minimum", "maximum", "minLength", "maxLength", "pattern", "enum"}
)
_EMPTY_CONSTRAINTS = Constraints()


@dataclass(frozen=True, slots=True)
class ValidatorShape:
    root: ObjectType
    id_type: tuple[TypeRef, ...]
    notes: tuple[str, ...]


def extract_json_schema(
    validator: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """
    The `$jsonSchema` of a collection validator, if it has exactly one.

    Looks at a top-level `$jsonSchema`, or a `$and` holding a single one.
    Validators made only of query operators return None.
    """
    direct = validator.get("$jsonSchema")
    if isinstance(direct, Mapping):
        return direct
    clauses = validator.get("$and")
    if isinstance(clauses, list):
        found = [
            clause["$jsonSchema"]
            for clause in clauses
            if isinstance(clause, Mapping)
            and isinstance(clause.get("$jsonSchema"), Mapping)
        ]
        if len(found) == 1:
            return found[0]
    return None


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _as_length_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if (
        isinstance(value, float)
        and math.isfinite(value)
        and value.is_integer()
    ):
        return int(value)
    return None


_CONSTRAINT_FIELDS: tuple[tuple[str, str], ...] = (
    ("minimum", "minimum"),
    ("maximum", "maximum"),
    ("min_length", "minLength"),
    ("max_length", "maxLength"),
    ("pattern", "pattern"),
)


def _constraints_payload(constraints: Constraints) -> dict[str, Any]:
    out: dict[str, Any] = {
        key: value
        for attr, key in _CONSTRAINT_FIELDS
        if (value := getattr(constraints, attr)) is not None
    }
    if constraints.enum is not None:
        out["enum"] = list(constraints.enum)
    if constraints.raw is not None:
        out["raw"] = json.loads(constraints.raw)
    return out


def _merge_constraints(
    items: list[Constraints], name: str, keyword: str, notes: list[str]
) -> Constraints:
    non_empty = [c for c in items if c != _EMPTY_CONSTRAINTS]
    if not non_empty:
        return _EMPTY_CONSTRAINTS
    first = non_empty[0]
    if all(c == first for c in non_empty[1:]):
        return first
    notes.append(
        f"{name}: conflicting constraints across {keyword} variants kept as raw"
    )
    return Constraints(
        raw=canonical_json(
            {keyword: [_constraints_payload(c) for c in non_empty]}
        )
    )


def _type_names(schema: Mapping[str, Any]) -> list[tuple[str, bool]]:
    """(name, is_bson_type) for every declared type, in order."""
    names: list[tuple[str, bool]] = []
    for keyword, is_bson in (("bsonType", True), ("type", False)):
        declared = schema.get(keyword)
        if isinstance(declared, str):
            names.append((declared, is_bson))
        elif isinstance(declared, list):
            names.extend((n, is_bson) for n in declared if isinstance(n, str))
    return names


class _JsonSchemaConverter:
    def __init__(self) -> None:
        self.notes: list[str] = []

    def object_type(self, schema: Mapping[str, Any], path: str) -> ObjectType:
        properties = schema.get("properties")
        properties = properties if isinstance(properties, Mapping) else {}
        required_list = schema.get("required")
        required = (
            set(required_list) if isinstance(required_list, list) else set()
        )
        fields = [
            self.field(
                name, sub, name in required, f"{path}.{name}".lstrip(".")
            )
            for name, sub in properties.items()
        ]
        for name in sorted(required - set(properties)):
            fields.append(
                FieldSchema(
                    name=name,
                    types=(AnyType(),),
                    required=True,
                    source="validator",
                )
            )
        dynamic = self._dynamic_keys(schema, path)
        if fields and dynamic is not None:
            self.notes.append(
                f"{path or '$'}: named fields together with "
                "additionalProperties or patternProperties: the generated "
                "class keeps the named fields, the type of the other keys "
                "is not kept"
            )
        return ObjectType(fields=tuple(fields), dynamic_keys=dynamic)

    def merge_variants(
        self, schema: Mapping[str, Any], base: ObjectType
    ) -> ObjectType:
        """The root with `anyOf` or `oneOf` (a validator of a collection of
        several kinds): its own fields, then the fields of every variant. A
        field is required only if the root or every variant requires it, and
        the types of a field in several variants are united."""
        variants: list[ObjectType] = []
        keyword = ""
        for name in ("anyOf", "oneOf"):
            alternatives = schema.get(name)
            if isinstance(alternatives, list):
                keyword = keyword or name
                for index, alternative in enumerate(alternatives):
                    if isinstance(alternative, Mapping):
                        self._note_object_unsupported(
                            alternative, f"$.{name}[{index}]"
                        )
                        variants.append(self.object_type(alternative, ""))
        if not variants:
            return base
        self.notes.append(f"$: root {keyword} merged into one object")
        merged: dict[str, FieldSchema] = {f.name: f for f in base.fields}
        for name in dict.fromkeys(f.name for v in variants for f in v.fields):
            found = [
                field
                for variant in variants
                for field in variant.fields
                if field.name == name
            ]
            types = tuple(dict.fromkeys(t for f in found for t in f.types))
            required = len(found) == len(variants) and all(
                f.required for f in found
            )
            nullable = any(f.nullable for f in found)
            if name in merged:
                own = merged[name]
                constraints = _merge_constraints(
                    [own.constraints, *(f.constraints for f in found)],
                    name,
                    keyword,
                    self.notes,
                )
                merged[name] = replace(
                    own,
                    types=tuple(dict.fromkeys((*own.types, *types))),
                    required=own.required or required,
                    nullable=own.nullable or nullable,
                    constraints=constraints,
                )
            else:
                constraints = _merge_constraints(
                    [f.constraints for f in found],
                    name,
                    keyword,
                    self.notes,
                )
                merged[name] = replace(
                    found[0],
                    types=types,
                    required=required,
                    nullable=nullable,
                    constraints=constraints,
                )
        keys = [
            d
            for d in (base.dynamic_keys, *(v.dynamic_keys for v in variants))
            if d is not None
        ]
        dynamic = None
        if keys:
            dynamic = DynamicKeys(
                keys[0].key_pattern
                if all(k.key_pattern == keys[0].key_pattern for k in keys)
                else None,
                tuple(dict.fromkeys(t for k in keys for t in k.value_types)),
            )
        return ObjectType(fields=tuple(merged.values()), dynamic_keys=dynamic)

    def _dynamic_keys(
        self, schema: Mapping[str, Any], path: str
    ) -> DynamicKeys | None:
        patterns = schema.get("patternProperties")
        if isinstance(patterns, Mapping) and patterns:
            key_pattern = next(iter(patterns)) if len(patterns) == 1 else None
            values: list[TypeRef] = []
            for pattern, sub in patterns.items():
                found, _ = self.types_of(sub, f"{path}[{pattern}]")
                values.extend(found)
            if len(patterns) > 1:
                self.notes.append(
                    f"{path or '$'}: several patternProperties merged "
                    "into one map"
                )
            return DynamicKeys(key_pattern, tuple(values))
        extra = schema.get("additionalProperties")
        if isinstance(extra, Mapping):
            found, _ = self.types_of(extra, f"{path}.*")
            return DynamicKeys(None, found)
        return None

    def field(
        self, name: str, schema: object, required: bool, path: str
    ) -> FieldSchema:
        if not isinstance(schema, Mapping):
            return FieldSchema(
                name, (AnyType(),), required=required, source="validator"
            )
        types, nullable = self.types_of(schema, path)
        return FieldSchema(
            name=name,
            types=types or (AnyType(),),
            required=required,
            nullable=nullable,
            source="validator",
            constraints=self._constraints(schema, path),
        )

    def types_of(
        self, schema: Mapping[str, Any], path: str
    ) -> tuple[tuple[TypeRef, ...], bool]:
        found, nullable = self._collect(schema, path)
        if nullable and not found:
            # only null is allowed: the value can be nothing else, so the
            # type is not known
            found.append(AnyType())
        return tuple(found), nullable

    def _collect(
        self, schema: Mapping[str, Any], path: str
    ) -> tuple[list[TypeRef], bool]:
        """The types of a schema without the filler for a null-only one, so
        an alternative that is only null does not turn a union into any."""
        found: list[TypeRef] = []
        nullable = False
        for keyword in ("anyOf", "oneOf"):
            alternatives = schema.get(keyword)
            if not isinstance(alternatives, list):
                continue
            for index, alternative in enumerate(alternatives):
                if not isinstance(alternative, Mapping):
                    continue
                sub_types, sub_null = self._collect(
                    alternative, f"{path}.{keyword}[{index}]"
                )
                found.extend(sub_types)
                nullable = nullable or sub_null
        names = _type_names(schema)
        if not names:
            if "properties" in schema or "patternProperties" in schema:
                names = [("object", True)]
            elif "items" in schema:
                names = [("array", True)]
        for name, is_bson in names:
            if name == "null":
                nullable = True
            elif name == "object":
                found.append(self.object_type(schema, path))
            elif name == "array":
                found.append(self._array_type(schema, path))
            else:
                table = _BSON_TYPES if is_bson else _JSON_TYPES
                mapped = table.get(name)
                if mapped is None:
                    self.notes.append(
                        f"{path or '$'}: unknown type {name!r}, treated as any"
                    )
                    found.append(AnyType())
                else:
                    found.extend(Scalar(bson_type) for bson_type in mapped)
        return found, nullable

    def _array_type(self, schema: Mapping[str, Any], path: str) -> ArrayType:
        items = schema.get("items")
        found: list[TypeRef] = []
        if isinstance(items, Mapping):
            sub_types, sub_null = self.types_of(items, f"{path}[]")
            found.extend(sub_types)
            if sub_null:
                found.append(Scalar(BsonType.NULL))
        elif isinstance(items, list):
            for index, item in enumerate(items):
                if isinstance(item, Mapping):
                    sub_types, _ = self.types_of(item, f"{path}[{index}]")
                    found.extend(sub_types)
        return ArrayType(items=tuple(found))

    def _note_object_unsupported(
        self, schema: Mapping[str, Any], path: str
    ) -> None:
        for keyword in schema:
            if keyword not in _HANDLED and keyword not in _IGNORED:
                self.notes.append(
                    f"{path}: unsupported keyword {keyword!r} ignored"
                )
        if schema.get("additionalProperties") is False:
            self.notes.append(
                f"{path}: unsupported keyword 'additionalProperties' ignored"
            )

    def _subschema_raw(
        self, schema: Mapping[str, Any], path: str
    ) -> dict[str, Any]:
        raw: dict[str, Any] = {}
        for keyword, value in schema.items():
            if keyword in _IGNORED:
                continue
            if keyword in _CONSTRAINT_KEYWORDS or keyword not in _HANDLED:
                raw[keyword] = value
                self.notes.append(
                    f"{path}: unsupported keyword {keyword!r} kept as raw"
                )
            elif keyword == "additionalProperties" and value is False:
                raw[keyword] = False
                self.notes.append(
                    f"{path}: unsupported keyword 'additionalProperties' kept as raw"
                )
        self._collect_nested_raw(schema, path, raw)
        return raw

    def _collect_nested_raw(
        self, schema: Mapping[str, Any], path: str, raw: dict[str, Any]
    ) -> None:
        for keyword in ("anyOf", "oneOf"):
            alternatives = schema.get(keyword)
            if not isinstance(alternatives, list):
                continue
            collected: list[dict[str, Any]] = []
            for index, alternative in enumerate(alternatives):
                if isinstance(alternative, Mapping):
                    found = self._subschema_raw(
                        alternative, f"{path}.{keyword}[{index}]"
                    )
                    if found:
                        collected.append(found)
            if collected:
                raw[keyword] = collected
        items = schema.get("items")
        if isinstance(items, Mapping):
            found = self._subschema_raw(items, f"{path}[]")
            if found:
                raw["items"] = found
        elif isinstance(items, list):
            item_raw = [
                found
                for index, item in enumerate(items)
                if isinstance(item, Mapping)
                and (found := self._subschema_raw(item, f"{path}[{index}]"))
            ]
            if item_raw:
                raw["items"] = item_raw
        patterns = schema.get("patternProperties")
        if isinstance(patterns, Mapping):
            pattern_raw = {
                pat: found
                for pat, sub in patterns.items()
                if isinstance(sub, Mapping)
                and (found := self._subschema_raw(sub, f"{path}[{pat}]"))
            }
            if pattern_raw:
                raw["patternProperties"] = pattern_raw
        extra = schema.get("additionalProperties")
        if isinstance(extra, Mapping):
            found = self._subschema_raw(extra, f"{path}.*")
            if found:
                raw["additionalProperties"] = found

    def _constraints(
        self, schema: Mapping[str, Any], path: str
    ) -> Constraints:
        raw: dict[str, Any] = {}
        for keyword, value in schema.items():
            if keyword in _HANDLED or keyword in _IGNORED:
                continue
            raw[keyword] = value
            self.notes.append(
                f"{path or '$'}: unsupported keyword {keyword!r} kept as raw"
            )
        if schema.get("additionalProperties") is False:
            raw["additionalProperties"] = False
            self.notes.append(
                f"{path or '$'}: unsupported keyword 'additionalProperties' kept as raw"
            )
        self._collect_nested_raw(schema, path, raw)
        minimum, maximum = schema.get("minimum"), schema.get("maximum")
        min_length: int | None = None
        if "minLength" in schema:
            min_length = _as_length_int(schema["minLength"])
            if min_length is None:
                raw["minLength"] = schema["minLength"]
                self.notes.append(
                    f"{path or '$'}: non-integer 'minLength' kept as raw"
                )
        max_length: int | None = None
        if "maxLength" in schema:
            max_length = _as_length_int(schema["maxLength"])
            if max_length is None:
                raw["maxLength"] = schema["maxLength"]
                self.notes.append(
                    f"{path or '$'}: non-integer 'maxLength' kept as raw"
                )
        pattern, enum = schema.get("pattern"), schema.get("enum")
        scalars: tuple[JsonScalar, ...] | None = None
        if isinstance(enum, list):
            if all(
                v is None or isinstance(v, str | int | float | bool)
                for v in enum
            ):
                scalars = tuple(enum)
            else:
                raw["enum"] = enum
                self.notes.append(
                    f"{path or '$'}: non-scalar 'enum' kept as raw"
                )
        return Constraints(
            minimum=minimum if _is_number(minimum) else None,
            maximum=maximum if _is_number(maximum) else None,
            min_length=min_length,
            max_length=max_length,
            pattern=pattern if isinstance(pattern, str) else None,
            enum=scalars,
            raw=canonical_json(raw) if raw else None,
        )


def from_json_schema(schema: object) -> ValidatorShape:
    """Convert the `$jsonSchema` of a validator into IR."""
    if not isinstance(schema, Mapping):
        raise IntrospectionError(
            f"a JSON Schema must be an object, got {type(schema).__name__}",
            hint='Give a JSON Schema as an object, for example {"bsonType": "object"}.',
        )
    declared = {name for name, _ in _type_names(schema)}
    if declared and "object" not in declared:
        raise IntrospectionError(
            f"the validator's root must be an object schema, got {sorted(declared)}",
            hint='Declare the root schema with bsonType "object".',
        )
    converter = _JsonSchemaConverter()
    root = converter.merge_variants(schema, converter.object_type(schema, ""))
    id_field = root.field("_id")
    id_type: tuple[TypeRef, ...] = (Scalar(BsonType.OBJECT_ID),)
    if id_field is not None:
        id_type = id_field.types
        root = ObjectType(
            fields=tuple(f for f in root.fields if f.name != "_id"),
            dynamic_keys=root.dynamic_keys,
        )
    for keyword in schema:
        if keyword not in _HANDLED and keyword not in _IGNORED:
            converter.notes.append(
                f"$: unsupported root keyword {keyword!r} ignored"
            )
    if schema.get("additionalProperties") is False:
        converter.notes.append(
            "$: unsupported root keyword 'additionalProperties' ignored"
        )
    return ValidatorShape(
        root=root, id_type=id_type, notes=tuple(sorted(set(converter.notes)))
    )

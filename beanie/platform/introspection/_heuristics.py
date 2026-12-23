"""
Guesses made on top of type inference: which fields look sensitive, which
strings look like a known format, and which field splits a collection into
different shapes.

Everything here works on counters, never on stored documents. Names flagged
as sensitive keep no value at all.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Collection, Mapping
from dataclasses import replace
from typing import Any

from beanie.platform.introspection._ir import (
    ArrayType,
    DiscriminatorHint,
    FieldSchema,
    ObjectType,
    TypeRef,
)

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_REDACTED = "<redacted>"
_JSON_SCHEMA_SECRET_KEYS = frozenset(
    {"enum", "pattern", "const", "default", "examples"}
)
_JSON_SCHEMA_LIST_KEYS = frozenset({"anyOf", "oneOf", "allOf"})


def _normalize(name: str) -> str:
    return _NON_ALNUM.sub("", name.lower())


def is_sensitive(name: str, patterns: Collection[str]) -> bool:
    """
    True when a field name contains any of the patterns.

    Case, underscores and dashes are ignored, so `api_key`, `apiKey` and
    `API-KEY` all match `apikey`. Matching is by substring on purpose: a
    false positive only means a field is redacted.
    """
    normalized = _normalize(name)
    return any(
        pattern in normalized
        for pattern in map(_normalize, patterns)
        if pattern
    )


def _path_is_sensitive(path: str, patterns: Collection[str]) -> bool:
    return any(is_sensitive(part, patterns) for part in path.split("."))


def _scrub_field(
    field: FieldSchema, types: tuple[TypeRef, ...]
) -> FieldSchema:
    hints = replace(
        field.hints,
        sensitive=True,
        enum_values=None,
        format=None,
    )
    constraints = replace(
        field.constraints,
        enum=None,
        pattern=None,
        raw=None,
    )
    return replace(field, types=types, hints=hints, constraints=constraints)


def _mark_type(
    kind: TypeRef, names: Collection[str], inherited: bool
) -> TypeRef:
    if isinstance(kind, ObjectType):
        return mark_sensitive(kind, names, inherited)
    if isinstance(kind, ArrayType):
        items = tuple(_mark_type(i, names, inherited) for i in kind.items)
        return replace(kind, items=items)
    return kind


def mark_sensitive(
    node: ObjectType, names: Collection[str], inherited: bool = False
) -> ObjectType:
    """
    The object with `hints.sensitive` set on every field whose name matches,
    and on everything inside such a field, with literal values cleared from
    hints and validator constraints.
    """
    fields: list[FieldSchema] = []
    for field in node.fields:
        flagged = (
            inherited
            or field.hints.sensitive
            or is_sensitive(field.name, names)
        )
        types = tuple(_mark_type(k, names, flagged) for k in field.types)
        if flagged:
            fields.append(_scrub_field(field, types))
        else:
            fields.append(replace(field, types=types))
    keys = node.dynamic_keys
    if keys is not None:
        # a map of objects: the fields of its values are named by no key
        values = tuple(
            _mark_type(k, names, inherited) for k in keys.value_types
        )
        keys = replace(keys, value_types=values)
    return replace(node, fields=tuple(fields), dynamic_keys=keys)


def _paths_in(kind: TypeRef, paths: Collection[str], prefix: str) -> TypeRef:
    if isinstance(kind, ObjectType):
        return mark_paths(kind, paths, prefix)
    if isinstance(kind, ArrayType):
        items = tuple(_paths_in(i, paths, prefix) for i in kind.items)
        return replace(kind, items=items)
    return kind


def mark_paths(
    node: ObjectType, paths: Collection[str], prefix: str = ""
) -> ObjectType:
    """
    The object with `hints.sensitive` set on the fields at the given paths
    (dotted, a list adds no segment) and on everything inside them, with
    literal values cleared from hints and constraints.
    """
    fields: list[FieldSchema] = []
    for field in node.fields:
        path = f"{prefix}{field.name}"
        if path in paths:
            types = tuple(_mark_type(k, (), True) for k in field.types)
            fields.append(_scrub_field(field, types))
        else:
            types = tuple(_paths_in(k, paths, f"{path}.") for k in field.types)
            fields.append(replace(field, types=types))
    return replace(node, fields=tuple(fields))


def _redact_json_schema(
    schema: Mapping[str, Any],
    names: Collection[str],
    *,
    inherited: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if inherited and key in _JSON_SCHEMA_SECRET_KEYS:
            continue
        if key in ("properties", "patternProperties") and isinstance(
            value, Mapping
        ):
            out[key] = {
                prop_name: (
                    _redact_json_schema(
                        prop_schema,
                        names,
                        inherited=(
                            inherited or _path_is_sensitive(prop_name, names)
                        ),
                    )
                    if isinstance(prop_schema, Mapping)
                    else prop_schema
                )
                for prop_name, prop_schema in value.items()
            }
        elif key in ("items", "additionalProperties") and isinstance(
            value, Mapping
        ):
            out[key] = _redact_json_schema(value, names, inherited=inherited)
        elif key in _JSON_SCHEMA_LIST_KEYS and isinstance(value, list):
            out[key] = [
                (
                    _redact_json_schema(item, names, inherited=inherited)
                    if isinstance(item, Mapping)
                    else item
                )
                for item in value
            ]
        else:
            out[key] = value
    return out


def redact_metadata(
    value: Any,
    names: Collection[str],
    *,
    inherited: bool = False,
) -> Any:
    """
    Redact literal values under sensitive field names in validator,
    partialFilterExpression, and view pipeline metadata while preserving keys
    and query structure.
    """
    if not names:
        return value
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str == "$jsonSchema" and isinstance(item, Mapping):
                out[key_str] = _redact_json_schema(
                    item, names, inherited=inherited
                )
            elif key_str.startswith("$"):
                out[key_str] = redact_metadata(
                    item, names, inherited=inherited
                )
            else:
                flagged = inherited or _path_is_sensitive(key_str, names)
                out[key_str] = redact_metadata(item, names, inherited=flagged)
        return out
    if isinstance(value, list):
        return [
            redact_metadata(item, names, inherited=inherited) for item in value
        ]
    return _REDACTED if inherited else value


_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_URI = re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://\S+")
_UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}"
)
_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?"
    r"(Z|[+-]\d{2}:?\d{2})?"
)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MAX_FORMAT_LENGTH = 256


def _valid_date(text: str) -> bool:
    try:
        datetime.date.fromisoformat(text[:10])
    except ValueError:
        return False
    return True


def detect_format(value: str) -> str | None:
    """JSON Schema style format name for a string, or None."""
    if len(value) > _MAX_FORMAT_LENGTH:
        return None
    if _UUID.fullmatch(value):
        return "uuid"
    if _DATETIME.fullmatch(value) and _valid_date(value):
        return "date-time"
    if _DATE.fullmatch(value) and _valid_date(value):
        return "date"
    if _URI.fullmatch(value):
        return "uri"
    if _EMAIL.fullmatch(value):
        return "email"
    return None


def choose_discriminator(
    candidates: Mapping[str, tuple[str, ...]],
    signatures: Mapping[tuple[str, ...], Mapping[tuple[str, str], int]],
    *,
    purity: float,
) -> DiscriminatorHint | None:
    """
    The candidate field whose values best predict the shape of a document.

    `signatures` maps the sorted field names of a document to how often each
    (field, value) pair was seen in documents of that shape. For every value
    of a candidate we find its dominant shape; the candidate qualifies when
    those dominant shapes cover at least `purity` of the documents and there
    are at least two different ones.
    """
    best: tuple[float, str, tuple[str, ...]] | None = None
    for field, values in sorted(candidates.items()):
        total = covered = 0
        dominants: set[tuple[str, ...]] = set()
        for value in values:
            counts = {
                signature: pairs[field, value]
                for signature, pairs in signatures.items()
                if pairs.get((field, value), 0) > 0
            }
            if not counts:
                continue
            dominant = max(counts, key=lambda sig: (counts[sig], sig))
            total += sum(counts.values())
            covered += counts[dominant]
            dominants.add(dominant)
        if not total or len(dominants) < 2:
            continue
        score = covered / total
        if score >= purity and (best is None or score > best[0]):
            best = (score, field, values)
    if best is None:
        return None
    return DiscriminatorHint(field=best[1], values=best[2])

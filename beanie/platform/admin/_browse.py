"""
Helpers for looking at collections and documents.

Everything here is plain functions on plain data, so it can be tested without
a database: turning the filter chips into a MongoDB filter, picking the
columns of a table, and showing any BSON value as a type and a short text.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import re
import uuid
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from bson import (
    Binary,
    Decimal128,
    Int64,
    ObjectId,
)
from bson.dbref import DBRef
from bson.errors import InvalidId
from markupsafe import Markup, escape

from beanie._cells import Cell, _type_of, describe
from beanie._codec.ejson import to_ejson
from beanie._codec.ids import NOT_AN_ID, IdCodec, uuid_binary
from beanie._odm.utils.error_text import with_hint
from beanie._text import shorten
from beanie.exceptions import InvalidIdError
from beanie.exceptions._admin import FilterError, PathError
from beanie.platform.admin._numbers import is_plain_number, plain_number
from beanie.platform.introspection._ir import (
    ArrayType,
    EnumType,
    FieldSchema,
    ObjectType,
    Scalar,
    TypeRef,
    objects_in,
)

# the `_id` types of the models a link can point at, when there are none
IdTypes = Mapping[str, tuple[TypeRef, ...]]
NO_IDS: IdTypes = MappingProxyType({})

OPS = {
    "is": "=",
    "is_not": "!=",
    "above": ">",
    "gte": ">=",
    "below": "<",
    "lte": "<=",
    "contains": "contains",
    "starts_with": "starts with",
    "exists": "exists",
    "missing": "is missing",
}
NO_VALUE = frozenset({"exists", "missing"})
_OPS_ORDERED = (
    "is",
    "is_not",
    "above",
    "gte",
    "below",
    "lte",
    "exists",
    "missing",
)
_OPS_STRING = ("is", "is_not", "contains", "starts_with", "exists", "missing")
_OPS_EQUALITY = ("is", "is_not", "exists", "missing")
_OPS_ALL = tuple(OPS.keys())
_ORDERED_BSON = frozenset(
    {"int", "long", "double", "decimal", "date", "timestamp"}
)
_EQUALITY_BSON = frozenset({"bool", "objectId", "uuid", "dbPointer"})
MAX_COLUMNS = 7
DEFAULT_COLUMNS = 8
RARE_FIELD = 0.2
SUBFIELDS_PER_OBJECT = 3
MAX_OUTLINE_ITEMS = 100
MAX_OUTLINE_DEPTH = 8
MAX_OUTLINE_NODES = 1500
OUTLINE_TEXT = 300
MAX_DRILL_COLUMNS = 12


# ------------------------------------------------------------------ filters


@dataclass(frozen=True, slots=True)
class Condition:
    field: str
    op: str
    value: str = ""

    def text(self) -> str:
        """The form it takes in an address: field|op|value."""
        return f"{self.field}|{self.op}|{self.value}"

    def label(self) -> str:
        shown = OPS[self.op]
        return f"{self.field} {shown} {self.value}".strip()


def parse_condition(text: str) -> Condition:
    parts = text.split("|", 2)
    if len(parts) < 2 or not parts[0].strip():
        raise FilterError(
            f"{text!r} is not a condition",
            hint="Write a condition as field|operator|value, for example `price|above|10`.",
        )
    field, op = parts[0].strip(), parts[1].strip()
    if op not in OPS:
        raise FilterError(
            f"unknown operator {op!r}; use one of: {', '.join(OPS)}",
            hint=f"Use one of: {', '.join(OPS)}.",
        )
    value = parts[2] if len(parts) > 2 else ""
    if op not in NO_VALUE and value == "":
        raise FilterError(
            f"the condition on {field!r} needs a value",
            hint="Add a value, for example `price|above|10`.",
        )
    return Condition(field, op, value)


def find_field(root: ObjectType, path: str) -> FieldSchema | None:
    """The schema of a field, following dots into objects and arrays."""
    current: Iterable[TypeRef] = (root,)
    found: FieldSchema | None = None
    for name in path.split("."):
        found = None
        for candidate in objects_in(current):
            found = candidate.field(name)
            if found is not None:
                break
        if found is None:
            return None
        current = found.types
    return found


def _scalars(field: FieldSchema | None) -> list[str]:
    if field is None:
        return []
    found: list[str] = []

    def walk(types: Iterable[TypeRef]) -> None:
        for kind in types:
            if isinstance(kind, Scalar):
                found.append(kind.bson_type)
            elif isinstance(kind, ArrayType):
                walk(kind.items)

    walk(field.types)
    return found


def coerce(
    text: str, field: FieldSchema | None, *, document_id: bool = False
) -> Any:
    """
    The value a text stands for, judged by what the field holds: numbers
    where the field holds numbers, a date where it holds dates, and so on.
    A text that does not fit stays a text. `document_id` says that the text is
    the `_id` of a document: an integer id is then digits with an optional
    minus sign, and a number of an id of no known type has the plain form. A
    field the schema does not know reads numbers the same strict way (`nan`,
    `inf` and `1_000` stay texts).
    """
    kinds = _scalars(field)
    lowered = text.strip().lower()
    nullable = field is not None and field.nullable
    if lowered == "null" and (not kinds or "null" in kinds or nullable):
        return None
    if lowered in ("true", "false") and (not kinds or "bool" in kinds):
        return lowered == "true"
    if is_uuid_field(field) and not document_id:
        # the text of a UUID `_id` is converted by the data service
        return uuid_value(text)
    too_large = False
    strict = document_id or not kinds
    for kind in kinds or ["int", "double"]:
        try:
            if kind in ("int", "long"):
                number = _integer(text, strict)
                if number is None:
                    continue
                if not -(2**63) <= number < 2**63:
                    too_large = True  # no 64 bit integer holds it
                    continue
                return number
            if kind == "double":
                if strict and not is_plain_number(text):
                    continue
                return float(text)
            if kind == "decimal":
                return Decimal128(Decimal(text))
            if kind == "objectId":
                return ObjectId(text)
            if kind == "date":
                return _date(text)
        except (ValueError, ArithmeticError, InvalidId):
            continue
    if too_large and "string" not in kinds:
        raise FilterError(
            f"'{text[:40]}' is too large for an integer field",
            hint="Use a number below 9223372036854775808.",
        )
    return text


_INTEGER_IDS = IdCodec(int)


def _integer(text: str, strict: bool) -> int | None:
    """An integer from a text, `None` when the text is not one. The text of
    the integer `_id` of a document, or of a field the schema does not know,
    follows the rule of the id codec (digits with an optional minus sign); any
    other integer field keeps what `int` reads (`ValueError` for a text that
    is not a number)."""
    if strict:
        found = _INTEGER_IDS.read(text)
        return None if found is NOT_AN_ID else int(found)
    return int(text)


def is_uuid_field(field: FieldSchema | None) -> bool:
    """Whether the schema says the field holds a UUID (a binary of subtype 4)."""
    return field is not None and any(
        isinstance(kind, Scalar)
        and kind.bson_type == "binData"
        and kind.subtype == 4
        for kind in field.types
    )


def uuid_value(text: str) -> Any:
    """The value of the text of a UUID, as the binary that finds it on every
    client; `FilterError` for a text that is none."""
    try:
        return uuid_binary(text.strip())
    except InvalidIdError as error:
        raise FilterError(error.args[0], hint=error.beanie_hint) from error


_YEAR_ONLY = re.compile(r"^\d{4}$")
_YEAR_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


def _date(text: str) -> dt.datetime:
    raw = text.strip()
    if _YEAR_ONLY.fullmatch(raw):
        return dt.datetime(int(raw), 1, 1, tzinfo=dt.UTC)
    year_month = _YEAR_MONTH.fullmatch(raw)
    if year_month is not None:
        return dt.datetime(
            int(year_month.group(1)),
            int(year_month.group(2)),
            1,
            tzinfo=dt.UTC,
        )
    moment = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)


_ID_CLASSES: dict[str, Any] = {
    "int": int,
    "long": int,
    "objectId": ObjectId,
    "uuid": uuid.UUID,
}


def _checked_id(text: str, value: Any, field: FieldSchema | None) -> Any:
    """The value of a condition on `_id`. A text that stays a text although
    the id has a type that no text of this kind fits (an integer, an ObjectId,
    a UUID) is a bad id: the same `InvalidIdError` as in the data service and
    in `Link` says why, with its hint, instead of a list that is empty without
    a word. An id of no known type, or one that may be a string, takes any
    text."""
    kinds = _scalars(field)
    if not isinstance(value, str) or not kinds or "string" in kinds:
        return value
    id_class = next((_ID_CLASSES[k] for k in kinds if k in _ID_CLASSES), None)
    if id_class is None or any(k not in _ID_CLASSES for k in kinds):
        return value
    try:
        return IdCodec(id_class).parse(text, strict=True)
    except InvalidIdError as error:
        raise FilterError(error.args[0], hint=error.beanie_hint) from error


def _guessed(
    field: FieldSchema | None, name: str, value: Any, text: str
) -> bool:
    """Whether the text was read as something else for a field that has no
    known scalar type: one the schema does not know, or one it knows only as
    an object (the id of a document has its own rule)."""
    return name != "_id" and not _scalars(field) and value != text


def id_value(text: str, id_field: FieldSchema) -> Any:
    """The text read as an `_id` of the type the schema declares (a number, an
    ObjectId or a UUID where the id has that type); `FilterError` for a text
    that is not one."""
    if is_uuid_field(id_field):
        return uuid_value(text)
    return _checked_id(
        text, coerce(text, id_field, document_id=True), id_field
    )


def link_value(text: str, target: str | None, ids: IdTypes) -> Any:
    """The id a link to `target` holds, from the text a person typed: read as
    the `_id` type the model of the target declares."""
    if target is None or target not in ids:
        raise FilterError(
            f"the id type of the link target {target!r} is not known",
            hint="Add the model of the target to the panel, or filter with "
            "a raw filter.",
        )
    return id_value(text, FieldSchema("_id", ids[target]))


def condition_filter(
    condition: Condition,
    root: ObjectType | None,
    ids: IdTypes = NO_IDS,
) -> dict[str, Any]:
    field = find_field(root, condition.field) if root is not None else None
    name = condition.field
    if condition.op == "exists":
        return {name: {"$exists": True}}
    if condition.op == "missing":
        return {name: {"$exists": False}}
    value = coerce(condition.value, field, document_id=name == "_id")
    if name == "_id":
        value = _checked_id(condition.value, value, field)
    # a field the schema does not know may hold the text or what it reads as
    readings = (
        [condition.value, value]
        if _guessed(field, name, value, condition.value)
        else None
    )
    if (
        field is not None
        and "dbPointer" in _scalars(field)
        and condition.op in ("is", "is_not")
    ):
        # a link is stored as a DBRef: the person types the id of the target
        name = f"{name}.$id"
        value = link_value(condition.value, field.hints.ref_collection, ids)
    if condition.op == "is":
        return {name: {"$in": readings}} if readings else {name: value}
    if condition.op == "is_not":
        if readings:
            return {name: {"$nin": readings}}
        return {name: {"$ne": value}}
    if condition.op == "above":
        return {name: {"$gt": value}}
    if condition.op == "gte":
        return {name: {"$gte": value}}
    if condition.op == "below":
        return {name: {"$lt": value}}
    if condition.op == "lte":
        return {name: {"$lte": value}}
    if condition.op == "starts_with":
        return {
            name: {"$regex": "^" + re.escape(condition.value), "$options": "i"}
        }
    return {name: {"$regex": re.escape(condition.value), "$options": "i"}}


def ops_for_field(field: FieldSchema | None) -> tuple[str, ...]:
    """The filter operator keys appropriate for a field's schema type."""
    if field is None:
        return _OPS_ALL
    if is_uuid_field(field) or field.hints.ref_collection is not None:
        return _OPS_EQUALITY
    kinds: set[str] = set()
    for kind in field.types:
        if isinstance(kind, Scalar):
            if kind.bson_type != "null":
                kinds.add(kind.bson_type)
        elif isinstance(kind, EnumType):
            kinds.add("string")
        elif isinstance(kind, ArrayType):
            for item in kind.items:
                if isinstance(item, Scalar) and item.bson_type != "null":
                    kinds.add(item.bson_type)
                elif isinstance(item, EnumType):
                    kinds.add("string")
                else:
                    return _OPS_ALL
        else:
            return _OPS_ALL
    if not kinds:
        return _OPS_ALL
    if kinds <= _ORDERED_BSON:
        return _OPS_ORDERED
    if kinds == {"string"}:
        return _OPS_STRING
    if kinds <= _EQUALITY_BSON:
        return _OPS_EQUALITY
    return _OPS_ALL


def field_ops_map(root: ObjectType | None) -> dict[str, list[str]]:
    """Map every known field path of `root` to its allowed operator keys."""
    if root is None:
        return {}
    return {
        path: list(ops_for_field(find_field(root, path)))
        for path in field_paths(root)
    }


def date_field_paths(root: ObjectType | None) -> list[str]:
    """Field paths of `root` whose declared schema holds a BSON date."""
    if root is None:
        return []
    return [
        path
        for path in field_paths(root)
        if "date" in _scalars(find_field(root, path))
    ]


_JSON_TOKEN = re.compile(
    r'(?P<string>"(?:\\.|[^"\\])*")(?P<after_str>\s*:)?'
    r"|(?P<bool>\btrue\b|\bfalse\b)"
    r"|(?P<null>\bnull\b)"
    r"|(?P<number>-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)"
)


def highlight_json(text: str) -> Markup:
    """Syntax-highlight JSON text using the panel's `--syn-*` CSS classes."""
    if not text:
        return Markup("")
    out: list[str] = []
    pos = 0
    last_key: str | None = None
    for match in _JSON_TOKEN.finditer(text):
        start, end = match.span()
        if start > pos:
            gap = text[pos:start]
            out.append(str(escape(gap)))
            if any(ch in gap for ch in "{},[]"):
                last_key = None
        if match.group("string") is not None:
            raw_str = match.group("string")
            after = match.group("after_str") or ""
            if after:
                out.append(
                    f'<span class="syn-key">{escape(raw_str)}</span>{escape(after)}'
                )
                last_key = raw_str
            else:
                if last_key == '"$oid"':
                    cls = "syn-id"
                elif last_key == '"$date"':
                    cls = "syn-date"
                else:
                    cls = "syn-string"
                out.append(f'<span class="{cls}">{escape(raw_str)}</span>')
                last_key = None
        elif match.group("bool") is not None:
            out.append(
                f'<span class="syn-bool">{escape(match.group("bool"))}</span>'
            )
            last_key = None
        elif match.group("null") is not None:
            out.append(
                f'<span class="syn-null">{escape(match.group("null"))}</span>'
            )
            last_key = None
        else:
            raw_num = match.group("number")
            cls = (
                "syn-dec"
                if "." in raw_num or "e" in raw_num or "E" in raw_num
                else "syn-int"
            )
            out.append(f'<span class="{cls}">{escape(raw_num)}</span>')
            last_key = None
        pos = end
    if pos < len(text):
        out.append(str(escape(text[pos:])))
    return Markup("".join(out))


_PY_KEYWORDS = frozenset(
    {
        "and",
        "as",
        "assert",
        "async",
        "await",
        "break",
        "class",
        "continue",
        "def",
        "del",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "from",
        "global",
        "if",
        "import",
        "in",
        "is",
        "lambda",
        "nonlocal",
        "not",
        "or",
        "pass",
        "raise",
        "return",
        "try",
        "while",
        "with",
        "yield",
    }
)

_PY_TOKEN = re.compile(
    r"(?P<comment>#[^\n]*)"
    r'|(?P<string>(?:[rRbBuUfF]{0,2})(?:"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'))'
    r"|(?P<number>\b(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d[\d_]*)?)\b)"
    r"|(?P<ident>\b[A-Za-z_][A-Za-z0-9_]*\b)"
)


def highlight_python(text: str) -> Markup:
    """Syntax-highlight Python text using the panel's `--syn-*` CSS classes."""
    if not text:
        return Markup("")
    out: list[str] = []
    pos = 0
    for match in _PY_TOKEN.finditer(text):
        start, end = match.span()
        if start > pos:
            out.append(str(escape(text[pos:start])))
        if match.group("comment") is not None:
            out.append(
                f'<span class="syn-comment">{escape(match.group("comment"))}</span>'
            )
        elif match.group("string") is not None:
            out.append(
                f'<span class="syn-string">{escape(match.group("string"))}</span>'
            )
        elif match.group("number") is not None:
            raw_num = match.group("number")
            is_dec = not raw_num.startswith(
                ("0x", "0X", "0b", "0B", "0o", "0O")
            ) and ("." in raw_num or "e" in raw_num or "E" in raw_num)
            cls = "syn-dec" if is_dec else "syn-int"
            out.append(f'<span class="{cls}">{escape(raw_num)}</span>')
        else:
            word = match.group("ident")
            if word in ("True", "False"):
                out.append(f'<span class="syn-bool">{escape(word)}</span>')
            elif word == "None":
                out.append(f'<span class="syn-null">{escape(word)}</span>')
            elif word in _PY_KEYWORDS:
                out.append(f'<span class="syn-kw">{escape(word)}</span>')
            elif word[0].isupper() and any(ch.islower() for ch in word):
                out.append(f'<span class="syn-class">{escape(word)}</span>')
            elif end < len(text) and text[end : end + 1] == "(":
                out.append(f'<span class="syn-fn">{escape(word)}</span>')
            else:
                out.append(str(escape(word)))
        pos = end
    if pos < len(text):
        out.append(str(escape(text[pos:])))
    return Markup("".join(out))


def build_filter(
    conditions: Sequence[Condition],
    root: ObjectType | None,
    ids: IdTypes = NO_IDS,
) -> dict[str, Any]:
    """All the conditions together (they are ANDed). `ids` are the `_id` types
    of the collections a link can point at, by collection name."""
    clauses = [condition_filter(c, root, ids) for c in conditions]
    if not clauses:
        return {}
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


# ------------------------------------------------------------------ columns


def columns_for(
    root: ObjectType,
    *,
    limit: int = MAX_COLUMNS,
) -> list[str]:
    """
    `_id` first, then the fields most documents have, then by name.
    """
    ranked = sorted(
        (f for f in root.fields if f.name != "_id"),
        key=lambda f: (-f.presence, f.name),
    )
    names = [f.name for f in ranked][: limit - 1]
    return ["_id", *names]


def default_columns(
    root: ObjectType,
    *,
    limit: int = DEFAULT_COLUMNS,
) -> list[str]:
    """
    The columns of a list nobody has set up: `_id`, the simple fields most
    documents have, the arrays (each one cell that opens), and one level of
    the nested objects (`address.city`), so the table shows more than the top
    level. At most `limit` columns.
    """
    simple: list[FieldSchema] = []
    arrays: list[FieldSchema] = []
    objects: list[FieldSchema] = []
    rare: list[FieldSchema] = []
    for item in root.fields:
        if item.name == "_id":
            continue
        if item.presence < RARE_FIELD:
            rare.append(item)
            continue
        only_objects = bool(item.types) and all(
            isinstance(t, ObjectType) for t in item.types
        )
        if only_objects:
            objects.append(item)
        elif any(isinstance(t, ArrayType) for t in item.types):
            arrays.append(item)
        else:
            simple.append(item)

    def ranked(fields: Iterable[FieldSchema]) -> list[FieldSchema]:
        return sorted(fields, key=lambda f: (-f.presence, f.name))

    columns = ["_id"]
    for item in [*ranked(simple), *ranked(arrays)]:
        columns.append(item.name)
    for item in ranked(objects):
        inner = next(t for t in item.types if isinstance(t, ObjectType))
        parts = [
            f"{item.name}.{sub.name}"
            for sub in ranked(inner.fields)
            if not any(
                isinstance(t, ObjectType | ArrayType) for t in sub.types
            )
        ][:SUBFIELDS_PER_OBJECT]
        columns.extend(parts or [item.name])
    columns.extend(item.name for item in ranked(rare))
    return columns[:limit]


MAX_SORT_KEYS = 5
MAX_FILTER_CONDITIONS = 20


def check_filter_conditions(f: Sequence[str]) -> None:
    """Refuse queries with more filter conditions than `MAX_FILTER_CONDITIONS`."""
    if len(f) > MAX_FILTER_CONDITIONS:
        raise FilterError(
            f"at most {MAX_FILTER_CONDITIONS} filter conditions are allowed "
            f"(got {len(f)})",
            hint="Remove some filter conditions and try again.",
        )


def sort_keys(text: str | None) -> list[tuple[str, int]]:
    """`-a,b.c` as [("a", -1), ("b.c", 1)], a key once, at most five."""
    keys: list[tuple[str, int]] = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        name, direction = (part[1:], -1) if part.startswith("-") else (part, 1)
        if name and all(name != known for known, _ in keys):
            keys.append((name, direction))
    return keys[:MAX_SORT_KEYS]


def sort_text(keys: list[tuple[str, int]]) -> str:
    """The keys as the text of an address, the other way round."""
    return ",".join(f"-{name}" if way < 0 else name for name, way in keys)


def sort_spec(text: str | None, root: ObjectType) -> dict[str, int] | None:
    """Keys like `-total,customer.name`, each a field the schema knows."""
    keys = sort_keys(text)
    if not keys:
        return None
    for name, _ in keys:
        if name != "_id" and find_field(root, name) is None:
            raise FilterError(
                f"cannot sort by {name!r}: no such field",
                hint="Sort by a field of the collection that the list shows.",
            )
    return dict(keys)


# ------------------------------------------------------------------- values


@dataclass(frozen=True, slots=True)
class Row:
    """One line of the document tree: how deep, the key, and the value."""

    depth: int
    key: str
    cell: Cell
    link: str | None = None
    value: Any = None


def reference_target(
    root: ObjectType | None, path: str, collections: Collection[str]
) -> str | None:
    """
    The collection an id field points to: what the schema says, else a
    collection named like the field (`customer_id` and `customer` give
    `customers`).
    """
    field = find_field(root, path) if root is not None else None
    target = field.hints.ref_collection if field is not None else None
    if target is None:
        base = re.sub(r"(_id|Id|_ref)$", "", path.rpartition(".")[2])
        plural = base[:-1] + "ies" if base.endswith("y") else base + "s"
        for candidate in (base, plural, base + "s", base + "es"):
            if candidate in collections:
                target = candidate
                break
    return target


LABEL_FIELDS = ("name", "title", "label", "full_name", "username", "email")


def label_of(
    document: Mapping[str, Any], field: str | None = None
) -> str | None:
    """
    A name for a document to show in place of its id, or None. `field` is the
    path the model chose for it (ModelAdmin.document_label); without it, or
    when the document has nothing there, the first of the usual names.
    """
    names = (field, *LABEL_FIELDS) if field else LABEL_FIELDS
    for name in names:
        value = get_path(document, name) if name else None
        if isinstance(value, str) and value:
            return value[:60]
    return None


TONES = {
    "ok": {
        "paid",
        "complete",
        "completed",
        "done",
        "active",
        "success",
        "succeeded",
        "ok",
        "approved",
        "delivered",
        "resolved",
        "enabled",
    },
    "info": {
        "shipped",
        "processing",
        "in progress",
        "sent",
        "queued",
        "running",
        "new",
        "open",
        "scheduled",
    },
    "warn": {
        "pending",
        "hold",
        "on hold",
        "waiting",
        "draft",
        "review",
        "paused",
        "trial",
    },
    "danger": {
        "refunded",
        "failed",
        "cancelled",
        "canceled",
        "error",
        "rejected",
        "declined",
        "expired",
        "blocked",
        "deleted",
        "disabled",
    },
}


def pill_tone(value: str) -> str:
    """The colour of a status written as a word: ok, info, warn, danger or neutral."""
    word = value.strip().lower().replace("_", " ").replace("-", " ")
    for tone, words in TONES.items():
        if word in words:
            return tone
    return "neutral"


MAX_GROUPED_DIGITS = 20


def grouped(value: Any) -> str | None:
    """Money and other fractions with thousands grouped, or None for the rest."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal128):
        dec = value.to_decimal()
        if not dec.is_finite() or abs(dec.adjusted()) >= MAX_GROUPED_DIGITS:
            return None
        return format(dec, "f")
    if isinstance(value, float):
        if not math.isfinite(value) or (
            value != 0.0
            and (
                abs(value) >= 10**MAX_GROUPED_DIGITS
                or abs(value) < 10 ** (-MAX_GROUPED_DIGITS)
            )
        ):
            return None
        return plain_number(value)
    return None


def tree(
    document: Mapping[str, Any],
    root: ObjectType | None,
    collections: Collection[str] = frozenset(),
    *,
    max_depth: int = 6,
    max_rows: int = 500,
) -> list[Row]:
    """A document as rows, nested values indented under their parents."""
    rows: list[Row] = []

    def link_for(path: str, value: Any) -> str | None:
        if isinstance(value, DBRef):
            return value.collection
        if not isinstance(value, ObjectId):
            return None
        return reference_target(root, path, collections)

    def walk(values: Any, depth: int, path: str) -> None:
        items = (
            values.items()
            if isinstance(values, Mapping)
            else enumerate(values)
        )
        for key, value in items:
            if len(rows) >= max_rows:
                return
            here = f"{path}.{key}" if path else str(key)
            schema_path = here if isinstance(values, Mapping) else path
            rows.append(
                Row(
                    depth,
                    str(key),
                    describe(value),
                    link_for(schema_path, value),
                    value,
                )
            )
            if depth < max_depth and isinstance(value, Mapping | list | tuple):
                walk(value, depth + 1, schema_path)

    walk(document, 0, "")
    return rows


# ------------------------------------------------------------------- schema


def field_paths(
    root: ObjectType,
    prefix: str = "",
    depth: int = 0,
) -> list[str]:
    """
    The field names a filter, a column or a statistic may use, nested ones
    with dots, and the members of arrays of objects (`items.sku`).
    """
    names: list[str] = []
    for item in root.fields:
        name = f"{prefix}{item.name}"
        names.append(name)
        if depth < 2:
            for kind in item.types:
                inner = [kind] if isinstance(kind, ObjectType) else []
                if isinstance(kind, ArrayType):
                    inner = [
                        t for t in kind.items if isinstance(t, ObjectType)
                    ]
                for obj in inner:
                    names.extend(field_paths(obj, name + ".", depth + 1))
    return names


_NON_WRITABLE_FIELDS = frozenset({"_id", "_deleted_at"})

_DETAIL_SCALAR_NAMES: dict[str, str] = {
    "double": "float",
    "int": "int",
    "long": "int",
    "date": "datetime",
    "timestamp": "datetime",
    "objectId": "ObjectId",
    "decimal": "Decimal128",
    "bool": "bool",
    "string": "string",
}


def _scalar_detail(kind: Scalar) -> str:
    if kind.bson_type == "binData":
        return "UUID" if kind.subtype == 4 else "bytes"
    return _DETAIL_SCALAR_NAMES.get(kind.bson_type, type_name(kind.bson_type))


def _ref_detail(kind: TypeRef) -> str:
    if isinstance(kind, Scalar):
        return _scalar_detail(kind)
    if isinstance(kind, EnumType):
        return "string"
    if isinstance(kind, ObjectType):
        return "object"
    if isinstance(kind, ArrayType):
        elem = next(
            (
                t
                for t in kind.items
                if not (isinstance(t, Scalar) and t.bson_type == "null")
            ),
            None,
        )
        return f"list[{_ref_detail(elem)}]" if elem is not None else "list"
    return "any"


def field_type_detail(field: FieldSchema) -> str:
    """Concise type label for IDE-style autocomplete detail hints."""
    first = next(
        (
            k
            for k in field.types
            if not (isinstance(k, Scalar) and k.bson_type == "null")
        ),
        None,
    )
    if field.hints.ref_collection:
        return "list[Link]" if isinstance(first, ArrayType) else "Link"
    if first is None:
        return "any"
    return _ref_detail(first)


def field_completion_items(
    root: ObjectType,
    *,
    writable_only: bool = False,
    max_depth: int = 4,
    prefix: str = "",
    depth: int = 0,
) -> list[dict[str, str]]:
    """Structured `{label, kind, detail}` items for schema fields and nested dot-paths."""
    items: list[dict[str, str]] = []
    for item in root.fields:
        name = f"{prefix}{item.name}"
        if writable_only and (
            item.name in _NON_WRITABLE_FIELDS
            or name in _NON_WRITABLE_FIELDS
            or item.hints.sensitive
        ):
            continue
        items.append(
            {
                "label": name,
                "kind": "field",
                "detail": field_type_detail(item),
            }
        )
        if depth < max_depth:
            for kind in item.types:
                inner = [kind] if isinstance(kind, ObjectType) else []
                if isinstance(kind, ArrayType):
                    inner = [
                        t for t in kind.items if isinstance(t, ObjectType)
                    ]
                for obj in inner:
                    items.extend(
                        field_completion_items(
                            obj,
                            writable_only=writable_only,
                            max_depth=max_depth,
                            prefix=name + ".",
                            depth=depth + 1,
                        )
                    )
    return items


FAMILY = {"int": "number", "long": "number", "double": "number"}
RARE_BELOW = 0.1
MAX_SCHEMA_ROWS = 400


@dataclass(frozen=True, slots=True)
class SchemaRow:
    """One field of the schema: where it is, what it holds and what to know."""

    path: str
    depth: int
    types: tuple[str, ...]
    present: float
    tags: tuple[str, ...] = ()
    mixed: tuple[str, ...] = ()
    link: str | None = None
    in_array: bool = False
    nullable: bool = False
    required: bool = False


TYPE_NAMES = {"decimal": "Decimal128", "objectId": "ObjectId"}


def type_name(bson_type: str) -> str:
    """A BSON type as the person knows it: `decimal` is `Decimal128`."""
    return TYPE_NAMES.get(bson_type, bson_type)


def type_label(kind: TypeRef) -> str:
    if isinstance(kind, Scalar):
        return type_name(kind.bson_type)
    if isinstance(kind, ArrayType):
        inner = sorted({type_label(item) for item in kind.items})
        return "array of " + (" or ".join(inner) if inner else "anything")
    if isinstance(kind, ObjectType):
        return "object"
    if isinstance(kind, EnumType):
        return "string · " + str(len(kind.values)) + " values"
    return "anything"


_PILL_KINDS = {
    "objectId": "id",
    "uuid": "id",
    "string": "string",
    "int": "int",
    "long": "int",
    "double": "int",
    "decimal": "dec",
    "date": "date",
    "timestamp": "date",
    "bool": "bool",
    "null": "null",
}


def type_pill(field: FieldSchema) -> tuple[str, str]:
    """A short type word for a field and the colour class it takes."""
    first = next(
        (
            k
            for k in field.types
            if not (isinstance(k, Scalar) and k.bson_type == "null")
        ),
        None,
    )
    if isinstance(first, Scalar):
        return type_name(first.bson_type), _PILL_KINDS.get(
            first.bson_type, "neutral"
        )
    if isinstance(first, EnumType):
        return "string", "string"
    if isinstance(first, ArrayType):
        return "array", "neutral"
    if isinstance(first, ObjectType):
        return "object", "neutral"
    return "any", "neutral"


def mixed_types(field: FieldSchema) -> tuple[str, ...]:
    """
    The scalar types a field holds when they are really different: a number
    and a string, a decimal and a double. Int next to double is normal.
    """
    seen: dict[str, str] = {}
    for kind in field.types:
        if isinstance(kind, Scalar) and kind.bson_type != "null":
            seen[FAMILY.get(kind.bson_type, kind.bson_type)] = kind.bson_type
    return tuple(sorted(seen.values())) if len(seen) > 1 else ()


def field_tags(field: Any, mixed: tuple[str, ...]) -> tuple[str, ...]:
    """The small labels of a schema row: required, nullable, sensitive..."""
    tags: list[str] = []
    if field.required:
        tags.append("required")
    if field.nullable:
        tags.append("nullable")
    if field.hints.sensitive:
        tags.append("sensitive")
    if field.presence < RARE_BELOW and not field.required:
        tags.append("rare")
    if mixed:
        tags.append("mixed types")
    return tuple(tags)


def flatten_fields(
    root: ObjectType,
    *,
    max_depth: int = 4,
    max_rows: int = MAX_SCHEMA_ROWS,
) -> list[SchemaRow]:
    """The schema as rows, nested fields below their parents with dotted paths."""
    rows: list[SchemaRow] = []

    def walk(
        node: ObjectType, prefix: str, depth: int, in_array: bool = False
    ) -> None:
        for field in node.fields:
            if len(rows) >= max_rows:
                return
            path = f"{prefix}{field.name}"
            mixed = mixed_types(field)
            rows.append(
                SchemaRow(
                    path=path,
                    depth=depth,
                    types=tuple(type_label(k) for k in field.types),
                    present=field.presence,
                    tags=field_tags(field, mixed),
                    mixed=mixed,
                    link=field.hints.ref_collection,
                    in_array=in_array,
                    nullable=field.nullable,
                    required=field.required,
                )
            )
            if depth + 1 < max_depth:
                for kind in field.types:
                    if isinstance(kind, ObjectType):
                        walk(kind, path + ".", depth + 1, in_array)
                    elif isinstance(kind, ArrayType):
                        for child in objects_in(kind.items):
                            walk(child, path + ".", depth + 1, True)

    walk(root, "", 0)
    return rows


# ------------------------------------------------------------------- queries


def parse_query(
    root: Any,
    f: list[str],
    raw: str | None,
    sort: str | None,
    ids: IdTypes = NO_IDS,
) -> tuple[dict[str, Any], list[Condition], dict[str, int] | None, str | None]:
    """
    The filter, the chips, the sort, and an error if there is one.

    A raw filter is the person's own MongoDB filter. The data service still
    checks it (JavaScript is always refused).
    """
    conditions: list[Condition] = []
    try:
        if raw and raw.strip():
            document = json.loads(raw)
            if not isinstance(document, dict):
                raise FilterError(
                    "a filter is a JSON object",
                    hint='Write the filter as a JSON object, for example {"status": "open"}.',
                )
            flt: dict[str, Any] = document
        else:
            check_filter_conditions(f)
            conditions = [parse_condition(text) for text in f]
            flt = build_filter(conditions, root, ids)
        order = sort_spec(sort, root) if root is not None else None
    except json.JSONDecodeError as error:
        return (
            {},
            conditions,
            None,
            f"The raw filter is not valid JSON: {error.msg}",
        )
    except FilterError as error:
        return {}, conditions, None, with_hint(error)
    return flt, conditions, order, None


# --------------------------------------------------------------------- JSON


def bson_json(value: Any) -> Any:
    """
    A value as extended JSON that keeps its types: `{"$oid": ...}` for an id,
    `{"$date": ...}` for a date. What the panel shows and its API returns.
    """
    return to_ejson(value, typed=True)


# ------------------------------------------------------------------- the model


def search_filter(paths: Collection[str], text: str) -> dict[str, Any]:
    """Documents where any of the fields contains the text, any letter case."""
    needle = text.strip()
    if not needle or not paths:
        return {}
    pattern = re.escape(needle)
    return {
        "$or": [
            {path: {"$regex": pattern, "$options": "i"}}
            for path in sorted(paths)
        ]
    }


def combine(*filters: Mapping[str, Any]) -> dict[str, Any]:
    """All of the filters at once; the empty ones are left out."""
    used = [dict(f) for f in filters if f]
    if not used:
        return {}
    return used[0] if len(used) == 1 else {"$and": used}


def order_spec(paths: Iterable[str]) -> dict[str, int] | None:
    """`["-price", "name"]` as a sort document, or None for no order."""
    spec = {
        (p[1:] if p.startswith(("+", "-")) else p): (-1 if p[0] == "-" else 1)
        for p in paths
    }
    return spec or None


def get_path(document: Mapping[str, Any], path: str) -> Any:
    """
    A value by a dotted path (`address.city`), None when it is not there. A
    path that goes through an array (`items.sku`) gives the list of the
    values found in its elements.
    """
    if path in document:
        return document[path]
    return _walk(document, path.split("."))


def _walk(value: Any, parts: list[str]) -> Any:
    if not parts:
        return value
    if isinstance(value, Mapping):
        return _walk(value.get(parts[0]), parts[1:])
    if isinstance(value, list | tuple):
        found: list[Any] = []
        for element in value:
            inner = _walk(element, parts)
            if isinstance(inner, list):
                found.extend(inner)
            elif inner is not None:
                found.append(inner)
        return found or None
    return None


# --------------------------------------------------------------- the outline


@dataclass
class Node:
    """
    A value as the list and JSON views show it: a cell for a plain value, or
    a container (`object` or `array`) with children in order. `size` is how
    many there are, `more` how many were left out, `cut` that the levels
    below were left out.
    """

    kind: str  # scalar, object, array
    cell: Cell | None = None
    json: Cell | None = None
    children: list[tuple[str, Node]] = dataclasses.field(default_factory=list)
    size: int = 0
    more: int = 0
    cut: bool = False
    href: str | None = None  # a reference: the page of the document it names


def _cell(value: Any) -> Cell:
    """A cell with long text cut and the whole text kept for the tooltip."""
    cell = describe(value)
    shown = shorten(cell.text, OUTLINE_TEXT + 1, "…")
    if shown == cell.text:
        return cell
    return Cell(cell.type, cell.kind, shown, cell.text)


def outline(
    value: Any,
    *,
    depth: int = MAX_OUTLINE_DEPTH,
    nodes: int = MAX_OUTLINE_NODES,
    ref_href: Callable[[str, Any], str | None] | None = None,
) -> Node:
    """
    A value as a tree for the list and JSON views, like Compass: an object
    has its fields in order, an array its elements by index. Depth, the
    number of children and the whole size are limited, and what is left out
    is counted, so one huge document cannot make a page that never loads.
    """
    budget = [nodes]

    def build(item: Any, level: int, path: str) -> Node:
        budget[0] -= 1
        if not isinstance(item, Mapping | list | tuple) or not item:
            if isinstance(item, Mapping):
                return Node(
                    "scalar",
                    cell=Cell("object", "neutral", "{} 0 fields"),
                    json=Cell("object", "neutral", "{}"),
                )
            if isinstance(item, list | tuple):
                return Node(
                    "scalar",
                    cell=Cell("array", "neutral", "[] 0 items"),
                    json=Cell("array", "neutral", "[]"),
                )
            return Node(
                "scalar",
                cell=_cell(item),
                json=json_literal(item),
                href=ref_href(path, item) if ref_href is not None else None,
            )
        size = len(item)
        kind = "object" if isinstance(item, Mapping) else "array"
        if level <= 0 or budget[0] <= 0:
            return Node(
                "scalar",
                cell=Cell(
                    kind,
                    "neutral",
                    ("{} " if kind == "object" else "[] ")
                    + _count(kind, size),
                ),
                json=Cell(
                    kind, "neutral", "{...}" if kind == "object" else "[...]"
                ),
                cut=True,
            )
        node = Node(kind, size=size)
        pairs = item.items() if isinstance(item, Mapping) else enumerate(item)
        for index, (key, child) in enumerate(pairs):
            if index >= MAX_OUTLINE_ITEMS or budget[0] <= 0:
                node.more = size - index
                node.cut = budget[0] <= 0
                break
            here = f"{path}.{key}" if path and kind == "object" else path
            if kind == "object" and not path:
                here = str(key)
            node.children.append((str(key), build(child, level - 1, here)))
        return node

    return build(value, depth, "")


def _count(kind: str, size: int) -> str:
    word = "field" if kind == "object" else "item"
    return f"{size} {word}{'' if size == 1 else 's'}"


def summary_of(node: Node) -> str:
    """`{} 5 fields` or `[] 3 items` for a container, nothing for a value."""
    if node.kind == "object":
        return "{} " + _count("object", node.size)
    if node.kind == "array":
        return "[] " + _count("array", node.size)
    return ""


def summary_parts(value: Any) -> list[str] | None:
    """
    The first values of an object as `key: value` pieces, to show in one
    line (`country: DE`, `city: Leipzig`), or None for anything else.
    """
    if not isinstance(value, Mapping):
        return None
    parts = []
    for key, inner in list(value.items())[:4]:
        if isinstance(inner, Mapping):
            text = "{...}"
        elif isinstance(inner, list | tuple):
            text = f"[{len(inner)}]"
        else:
            text = describe(inner).text
        parts.append(f"{key}: {text[:40]}")
    return parts


def json_literal(value: Any) -> Cell:
    """A value as extended JSON, the way Compass writes it in its JSON view."""
    type_name, kind = _type_of(value)
    text: str
    if value is None:
        text = "null"
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, Int64):
        text = f"NumberLong({int(value)})"
    elif isinstance(value, int | float):
        text = json.dumps(value)
    elif isinstance(value, Decimal128):
        text = f'NumberDecimal("{value.to_decimal()}")'
    elif isinstance(value, ObjectId):
        text = f'ObjectId("{value}")'
    elif isinstance(value, DBRef):
        text = (
            f'{{"$ref": {json.dumps(value.collection, ensure_ascii=False)}, '
            f'"$id": {json_literal(value.id).text}}}'
        )
    elif isinstance(value, dt.datetime | dt.date):
        text = f'ISODate("{value.isoformat()}")'
    elif isinstance(value, Binary | bytes):
        text = f"BinData({len(value)} bytes)"
    elif isinstance(value, uuid.UUID):
        text = f'UUID("{value}")'
    elif isinstance(value, str):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = json.dumps(str(value), ensure_ascii=False)
    return Cell(type_name, kind, shorten(text, OUTLINE_TEXT + 1, "…"), text)


# -------------------------------------------------------------- going inside


MAX_INSIDE_PATH = 4096
MAX_INSIDE_PATH_STEPS = 64


def validate_inside_path(path: str) -> list[str]:
    """Validate inside-view path length and step count; return decoded parts."""
    if not path:
        return []
    if len(path) > MAX_INSIDE_PATH:
        raise PathError(
            "this path is too long",
            hint="Use a shorter path inside the document.",
        )
    raw_parts = path.split(".")
    if len(raw_parts) > MAX_INSIDE_PATH_STEPS:
        raise PathError(
            f"this path has too many steps (at most {MAX_INSIDE_PATH_STEPS})",
            hint="Use a shorter path inside the document.",
        )
    return [decode_path_segment(p) for p in raw_parts]


def encode_path_segment(part: str) -> str:
    """Escape `~` and `.` in one key so inside-view paths stay unambiguous."""
    return part.replace("~", "~0").replace(".", "~1")


def decode_path_segment(part: str) -> str:
    """Inverse of `encode_path_segment`."""
    return part.replace("~1", ".").replace("~0", "~")


def join_path(parts: Sequence[str]) -> str:
    """Join document keys/indices into one encoded inside-view path."""
    return ".".join(encode_path_segment(p) for p in parts)


def split_path(path: str) -> list[str]:
    """Split an encoded inside-view path into decoded keys/indices."""
    return [decode_path_segment(p) for p in path.split(".")]


def _is_canonical_index(part: str) -> bool:
    """Whether `part` is a canonical non-negative integer array index (`0`, `1`,
    `12`), rejecting leading zeros (`00`, `01`) and non-ASCII digits."""
    return part == "0" or (
        part.isascii() and part.isdigit() and not part.startswith("0")
    )


def dig(document: Any, path: str) -> Any:
    """
    The value at an exact path: keys of objects and indexes of arrays
    (`departments.0.employees.1.name`). Unlike `get_path` it does not look
    through arrays, so it names one place.
    """
    value = document
    parts = validate_inside_path(path)
    for part in parts:
        if isinstance(value, Mapping) and part in value:
            value = value[part]
        elif isinstance(value, list | tuple) and _is_canonical_index(part):
            index = int(part)
            if index >= len(value):
                raise PathError(
                    f"there is no element {part} here",
                    hint="Use an index inside the list.",
                )
            value = value[index]
        else:
            raise PathError(
                f"there is nothing called {part!r} here",
                hint="Use a key that exists in the document.",
            )
    return value


@dataclass(frozen=True, slots=True)
class Crumb:
    label: str
    path: str


def crumbs(path: str) -> list[Crumb]:
    """The steps of a path, each with the path that ends at it."""
    validate_inside_path(path)
    steps: list[Crumb] = []
    parts = [p for p in path.split(".") if p]
    for index, part in enumerate(parts):
        steps.append(
            Crumb(decode_path_segment(part), ".".join(parts[: index + 1]))
        )
    return steps

"""Describe any BSON or Python value as a typed cell for tables and notebooks."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from bson import Binary, Decimal128, Int64, ObjectId, Regex, Timestamp
from bson.dbref import DBRef

from beanie._codec.ids import id_text, is_uuid_binary
from beanie._text import shorten

SHORT_TEXT = 80


@dataclass(frozen=True, slots=True)
class Cell:
    """A value ready to show: its type, a class for its colour, and text."""

    type: str
    kind: str
    text: str
    full: str = ""


# The first match wins, so bool comes before int and Int64 before int.
_TYPES: tuple[tuple[tuple[type, ...], str, str], ...] = (
    ((bool,), "bool", "bool"),
    ((Int64,), "long", "int"),
    ((int,), "int", "int"),
    ((float,), "double", "int"),
    ((Decimal128, Decimal), "Decimal128", "dec"),
    ((str,), "string", "string"),
    ((ObjectId,), "ObjectId", "id"),
    ((DBRef,), "DBRef", "id"),
    ((dt.datetime, dt.date), "date", "date"),
    ((Mapping,), "object", "neutral"),
    ((list, tuple), "array", "neutral"),
    ((Binary, bytes), "binary", "neutral"),
    ((uuid.UUID,), "uuid", "id"),
    ((Regex,), "regex", "neutral"),
    ((Timestamp,), "timestamp", "date"),
)

# Every CSS class kind `describe()` can emit — single source of truth for tables and notebooks.
CELL_KINDS: frozenset[str] = frozenset(
    {"null", "neutral", *(kind for _, _, kind in _TYPES)}
)


def _type_of(value: Any) -> tuple[str, str]:
    if value is None:
        return "null", "null"
    if is_uuid_binary(value):
        return "uuid", "id"
    for types, name, kind in _TYPES:
        if isinstance(value, types):
            return name, kind
    return type(value).__name__, "neutral"


def describe(
    value: Any, *, table: bool = False, short: int = SHORT_TEXT
) -> Cell:
    """A value as a type and text. In a table text is cut short."""
    type_name, kind = _type_of(value)
    if value is None:
        return Cell(type_name, kind, "null")
    if isinstance(value, bool):
        return Cell(type_name, kind, "true" if value else "false", "")
    if isinstance(value, dt.datetime):
        text = value.strftime("%Y-%m-%d %H:%M:%S")
        return Cell(type_name, kind, text)
    if isinstance(value, dt.date):
        return Cell(type_name, kind, value.isoformat())
    if isinstance(value, Mapping):
        return Cell(type_name, kind, f"{{…}} {len(value)} keys")
    if isinstance(value, list | tuple):
        return Cell(type_name, kind, f"[{len(value)}]")
    if is_uuid_binary(value):
        value = value.as_uuid()
    if isinstance(value, Binary | bytes):
        return Cell(type_name, kind, f"{len(value)} bytes")
    if isinstance(value, DBRef):
        return Cell(type_name, kind, id_text(value.id), id_text(value.id))
    text = (
        str(value.to_decimal())
        if isinstance(value, Decimal128)
        else str(value)
    )
    if table:
        return Cell(type_name, kind, shorten(text, short + 1, "…"), text)
    return Cell(type_name, kind, text, text)

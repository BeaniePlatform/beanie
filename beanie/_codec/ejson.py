"""
The one Extended JSON layer: values between JSON and BSON.

Agents and web clients speak JSON, the database speaks BSON. `from_ejson`
reads Extended JSON (`{"$oid": ...}`, `{"$date": ...}`) into real values and
leaves query operators such as `$gt` alone. `to_ejson` makes documents safe
to serialise, either as plain readable values or, with `typed=True`, as
Extended JSON that `from_ejson` reads back to equal values (a number stays
a number: an `Int64` is a plain integer in both forms, and a `Code` is its
text). A float that is not a
number (NaN, Infinity) is `{"$numberDouble": "NaN"}` in both forms, which is
valid JSON; a plain date is UTC with `Z`.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import math
import uuid
from collections.abc import Mapping
from typing import Any

from bson import Binary, Decimal128, Int64, ObjectId, json_util
from bson.binary import UuidRepresentation
from bson.errors import BSONError

from beanie._codec.ids import is_uuid_binary
from beanie._text import shorten
from beanie.exceptions import AccessError

# the nesting limit of a BSON document: a value deeper than this cannot be
# stored, and an input deeper than this is refused with a message instead of
# ending in the recursion limit of Python
MAX_DEPTH = 100
# what a result adds around a document it holds (the page, the list of
# documents, the answer): the output walk allows a stored document of the
# full depth inside them
OUTPUT_WRAPPING = 8
# the typed form writes a UUID as the binary of subtype 4, as the database
# stores it (the default options refuse a native UUID)
_TYPED = json_util.JSONOptions(
    json_mode=json_util.JSONMode.RELAXED,
    uuid_representation=UuidRepresentation.STANDARD,
)


def _word_of(value: float) -> str:
    """The word of a float that is not a number, as Extended JSON spells it
    (chosen by the value, so a float subclass with its own `repr` works)."""
    if value != value:
        return "NaN"
    return "Infinity" if value > 0 else "-Infinity"


def _too_deep(limit: int = MAX_DEPTH) -> AccessError:
    return AccessError(
        f"the value is nested more than {limit} levels",
        hint=f"A document holds at most {MAX_DEPTH} levels of objects and "
        "lists; send a shallower value.",
    )


def from_ejson(value: Any, *, _depth: int = 1) -> Any:
    """Read Extended JSON into BSON values, leaving plain values alone."""
    if isinstance(value, Mapping | list | tuple) and _depth > MAX_DEPTH:
        raise _too_deep()
    if isinstance(value, Mapping):
        converted = {
            key: from_ejson(inner, _depth=_depth + 1)
            for key, inner in value.items()
        }
        return _read_object(converted)
    if isinstance(value, list | tuple):
        return [from_ejson(inner, _depth=_depth + 1) for inner in value]
    return value


def _read_object(found: dict[str, Any]) -> Any:
    """One object of Extended JSON: a typed value, or the object itself."""
    if "$regex" in found and not found.keys() <= {"$regex", "$options"}:
        # the operator `$regex` with other operators next to it is a filter,
        # not a BSON regular expression: keep every key for the server
        return found
    try:
        return json_util.object_hook(found)
    except (
        BSONError,
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
    ) as error:
        # the keys name the type (`$oid`); the values are the client's text
        keys = shorten(", ".join(str(key) for key in found), 80)
        raise AccessError(
            f"the value with {keys} is not valid Extended JSON",
            hint='Write the type as Extended JSON, for example {"$oid": '
            '"65f000000000000000000001"}, {"$date": "2026-01-01T00:00:00Z"} '
            'or {"$numberLong": "5"}.',
        ) from error


def from_json_text(text: str) -> Any:
    """Read a text of Extended JSON (a form, a spec) into BSON values. A text
    that is not JSON raises `ValueError`, one nested too deep `AccessError`."""
    return from_ejson(json.loads(text))


def to_ejson(
    value: Any,
    *,
    typed: bool = False,
    longs: bool = False,
    _depth: int = 1,
) -> Any:
    """A JSON-safe copy of a document, list or value. With `longs` an `Int64`
    stays a `{"$numberLong": ...}` (relaxed JSON would read it back as a
    plain int, `from_ejson` of the copy would lose the type)."""
    if (
        isinstance(value, Mapping | list | tuple)
        and _depth > MAX_DEPTH + OUTPUT_WRAPPING
    ):
        raise _too_deep(MAX_DEPTH + OUTPUT_WRAPPING)
    if isinstance(value, Mapping):
        return {
            str(key): to_ejson(
                inner, typed=typed, longs=longs, _depth=_depth + 1
            )
            for key, inner in value.items()
        }
    if isinstance(value, list | tuple):
        return [
            to_ejson(inner, typed=typed, longs=longs, _depth=_depth + 1)
            for inner in value
        ]
    if isinstance(value, float) and not math.isfinite(value):
        # valid JSON, and `from_ejson` reads it back as the float
        return {"$numberDouble": _word_of(value)}
    if longs and isinstance(value, Int64):
        return {"$numberLong": str(int(value))}
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if typed:
        return json.loads(json_util.dumps(value, json_options=_TYPED))
    return _plain(value)


def _plain(value: Any) -> Any:
    if isinstance(value, ObjectId | Decimal128 | uuid.UUID):
        return str(value)
    if isinstance(value, dt.datetime):
        # one plain form: UTC with Z, whatever the zone (a naive one is UTC)
        if value.tzinfo is not None:
            value = value.astimezone(dt.UTC).replace(tzinfo=None)
        return value.isoformat(timespec="milliseconds") + "Z"
    if isinstance(value, dt.date):
        return value.isoformat()
    if is_uuid_binary(value):
        return str(value.as_uuid())
    if isinstance(value, Binary | bytes | bytearray):
        return base64.b64encode(bytes(value)).decode("ascii")
    return json.loads(json_util.dumps(value))

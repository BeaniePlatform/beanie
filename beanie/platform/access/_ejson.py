"""
Id coercion for the data service.

`coerce_ids` uses what the schema says about `_id` so that a plain string
finds the document: with ObjectId ids, `{"_id": "65f..."}` becomes an
ObjectId filter. The values between JSON and BSON are in
`beanie._codec.ejson`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from bson import ObjectId

from beanie._codec.ids import NOT_AN_ID, IdCodec, uuid_binary
from beanie.exceptions import AccessError

_LOGICAL = frozenset({"$and", "$or", "$nor"})
_SINGLE = frozenset({"$eq", "$ne", "$gt", "$gte", "$lt", "$lte"})
_MANY = frozenset({"$in", "$nin"})
# operators whose text is a word, not an id
_WORDS = frozenset({"$type", "$regex", "$options", "$comment"})


# ---------------------------------------------------------------- id coercion


_OBJECT_IDS = IdCodec(ObjectId)
_INTEGERS = IdCodec(int)


def _object_id(value: str) -> ObjectId:
    found: ObjectId = _OBJECT_IDS.parse(value)
    return found


def _integer(value: str) -> int:
    return int(_INTEGERS.parse(value))


def _guess_object_id(value: str) -> ObjectId | str:
    """The documented guess for a collection whose schema names no single id
    type: 24 hex digits are an ObjectId, any other text stays text."""
    found = _OBJECT_IDS.read(value)
    return value if found is NOT_AN_ID else found  # type: ignore[no-any-return]


GUESS = "guess"
_CONVERTERS = {
    "objectId": _object_id,
    "int": _integer,
    "uuid": uuid_binary,
    GUESS: _guess_object_id,
}


def coerce_ids(
    filter: Mapping[str, Any], id_kind: str | None
) -> dict[str, Any]:
    """
    A copy of a filter with string `_id` values turned into the id type.

    Only `_id` is touched, at the top level and inside `$and`, `$or`, `$nor`
    and `$not`. Values that are not strings are kept as they are. A text under
    an operator that cannot be read as an id is refused with a hint, so it does
    not silently match nothing. A comparison of `_id` inside `$expr` is not
    read: write the id as Extended JSON there.
    """
    convert = _CONVERTERS.get(id_kind or "")
    if convert is None:
        return dict(filter)
    result: dict[str, Any] = {}
    for key, value in filter.items():
        if key in _LOGICAL and isinstance(value, list | tuple):
            result[key] = [
                coerce_ids(clause, id_kind)
                if isinstance(clause, Mapping)
                else clause
                for clause in value
            ]
        elif key == "_id":
            result[key] = _coerce_id_value(value, convert)
        else:
            result[key] = value
    return result


def _coerce_id_value(value: Any, convert: Any) -> Any:
    if isinstance(value, str):
        return convert(value)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for operator, operand in value.items():
            if operator in _SINGLE and isinstance(operand, str):
                out[operator] = convert(operand)
            elif operator == "$not" and isinstance(operand, Mapping):
                out[operator] = _coerce_id_value(operand, convert)
            elif isinstance(operand, str) and operator not in _WORDS:
                raise AccessError(
                    f"a text under {operator} on _id cannot be read as an id",
                    hint="Write the id as Extended JSON inside this operator, "
                    'for example {"$oid": "65f000000000000000000001"}.',
                )
            elif operator in _MANY and isinstance(operand, list | tuple):
                out[operator] = [
                    convert(item) if isinstance(item, str) else item
                    for item in operand
                ]
            else:
                out[operator] = operand
        return out
    return value

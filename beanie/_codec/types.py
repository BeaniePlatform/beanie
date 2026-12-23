"""The one table of the BSON kind of a Python type or value.

Two questions have one answer here: "which BSON kind does this Python class
stand for" (`kind_of_type`, used when a model is read) and "which BSON kind
is this decoded value" (`kind_of_value`, used when data is sampled). The
rows are in a fixed order and the first row that fits decides, so a class
that is a subclass of another (Int64 of int, Binary of bytes, Code of str,
bool of int) stands before the class it extends.

A kind is a pair: the name of the BSON type and the subtype of binary data
(None when there is none or when it is not known).
"""

import datetime
import decimal
import re
import uuid
from dataclasses import dataclass

from bson import (
    Binary,
    Code,
    DatetimeMS,
    DBRef,
    Decimal128,
    Int64,
    MaxKey,
    MinKey,
    ObjectId,
    Regex,
    Timestamp,
)

Kind = tuple[str, int | None]

INT32_MIN = -(2**31)
INT32_MAX = 2**31 - 1


@dataclass(frozen=True, slots=True)
class TypeRow:
    """One row: a BSON kind and the Python classes that stand for it.

    `type_classes` answer `kind_of_type` (a class of a model), `value_classes`
    answer `kind_of_value` (a decoded value); a row may serve only one of
    them. `by_size` marks the row whose value is `int` or `long` by its size,
    `value_subtype` the row whose value carries its own binary subtype."""

    bson_type: str
    subtype: int | None = None
    type_classes: tuple[type, ...] = ()
    value_classes: tuple[type, ...] = ()
    by_size: bool = False
    value_subtype: bool = False


TABLE: tuple[TypeRow, ...] = (
    TypeRow("bool", None, (bool,), (bool,)),
    TypeRow("long", None, (Int64,), (Int64,)),
    TypeRow("int", None, (int,), (int,), by_size=True),
    TypeRow("double", None, (float,), (float,)),
    # Code is a str: its row stands before the row of str (values only)
    TypeRow("javascript", None, (), (Code,)),
    TypeRow("string", None, (str,), (str,)),
    TypeRow("objectId", None, (ObjectId,), (ObjectId,)),
    TypeRow(
        "date",
        None,
        (datetime.datetime, datetime.date),
        (datetime.datetime, DatetimeMS),
    ),
    TypeRow(
        "decimal",
        None,
        (decimal.Decimal, Decimal128),
        (Decimal128, decimal.Decimal),
    ),
    # Binary is bytes: its row stands before the row of bytes
    TypeRow("binData", None, (Binary,), (Binary,), value_subtype=True),
    TypeRow("binData", 4, (uuid.UUID,), (uuid.UUID,)),
    TypeRow(
        "binData",
        0,
        (bytes, bytearray),
        (bytes, bytearray, memoryview),
    ),
    TypeRow("regex", None, (re.Pattern,), (Regex, re.Pattern)),
    TypeRow("timestamp", None, (), (Timestamp,)),
    TypeRow("minKey", None, (), (MinKey,)),
    TypeRow("maxKey", None, (), (MaxKey,)),
    TypeRow("dbPointer", None, (DBRef,), (DBRef,)),
)


def kind_of_type(cls: type) -> Kind | None:
    """The BSON kind that the class `cls` stands for, or None."""
    for row in TABLE:
        if row.type_classes and issubclass(cls, row.type_classes):
            return row.bson_type, row.subtype
    return None


def kind_of_value(value: object) -> Kind:
    """The BSON kind of a decoded non-container, non-null value; `unknown`
    when no row fits."""
    for row in TABLE:
        if row.value_classes and isinstance(value, row.value_classes):
            if row.by_size and isinstance(value, int):
                fits = INT32_MIN <= value <= INT32_MAX
                return ("int" if fits else "long"), None
            if row.value_subtype and isinstance(value, Binary):
                return row.bson_type, value.subtype
            return row.bson_type, row.subtype
    return "unknown", None


# The name of the annotation that a plain BSON kind is written as in a model.
# The builder resolves the names to classes, the code generator writes them as
# text; `date`, `null` and `binData` have their own rules in both because the
# form depends on the subtype or on an import.
ANNOTATION_NAMES: dict[str, str] = {
    "string": "str",
    "int": "int",
    "long": "int",
    "double": "float",
    "bool": "bool",
    "objectId": "PydanticObjectId",
    "decimal": "DecimalAnnotation",
}


# The BSON kinds of the table, each once, in the order of the rows.
BSON_KINDS: tuple[str, ...] = tuple(
    dict.fromkeys(row.bson_type for row in TABLE)
)

# The kinds a JSON Schema "number" stands for.
NUMBER_KINDS: tuple[str, ...] = ("int", "long", "double", "decimal")

# expected BSON kind -> the kinds in stored data that it can read
ACCEPTS: dict[str, frozenset[str]] = {
    "string": frozenset({"string"}),
    "int": frozenset({"int", "long"}),
    "long": frozenset({"int", "long"}),
    "double": frozenset({"double", "int", "long"}),
    "bool": frozenset({"bool"}),
    "objectId": frozenset({"objectId", "string"}),
    "date": frozenset({"date", "string"}),
    "decimal": frozenset({"decimal", "double", "int", "long", "string"}),
}

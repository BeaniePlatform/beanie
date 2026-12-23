"""
Rows of a Frame as a table of pandas, polars or pyarrow (`Frame.to_pandas()`
and the like). The libraries are optional extras, imported when used.
"""

from collections.abc import Iterable
from typing import Any

from bson import DBRef, ObjectId
from bson.decimal128 import Decimal128
from pydantic import BaseModel

from beanie._odm.fields.link import Link
from beanie._odm.fields.sensitive_value import Sensitive
from beanie._optional import require


def library(module: str, extra: str) -> Any:
    """The module, or an error that says which extra installs it."""
    return require(module, extra=extra)


def _stable_key(item: Any) -> tuple[str, str]:
    return (type(item).__name__, repr(item))


def _plain(value: Any) -> Any:
    """A cell of the table: the value as plain data.
    A `Sensitive` wrapper is revealed, an ObjectId is text, a set is a list
    (sorted when the items compare, else by type name and text), a Decimal128
    is a Decimal (a float for NaN and Infinity), a DBRef is a small dict
    (`collection`, `id` and `database` when it has one) and a Link is the same
    dict as its reference (a model row dumps its Link as a DBRef, so a model
    row and a raw row give the same cell)."""
    if isinstance(value, Sensitive):
        return _plain(value.reveal())
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, Decimal128):
        number = value.to_decimal()
        # NaN and Infinity do not fit a decimal column: they are floats
        return number if number.is_finite() else float(number)
    if isinstance(value, DBRef):
        reference: dict[str, Any] = {
            "collection": value.collection,
            "id": _plain(value.id),
        }
        if value.database is not None:
            reference["database"] = value.database
        return reference
    if isinstance(value, Link):
        return _plain(value.ref)
    if isinstance(value, set | frozenset):
        items = [_plain(item) for item in value]
        try:
            return sorted(items)
        except (TypeError, ArithmeticError):
            # items that do not compare (dicts, int with str, a NaN): a
            # stable order, the same in every process
            return sorted(items, key=_stable_key)
    if isinstance(value, BaseModel):
        return _plain(value.model_dump())
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def _python_names(row: Any) -> Any:
    """The stored `_id` is read as `id`, the Python name, so a model row and a
    raw row have the same column. A row that holds an `id` of its own keeps
    both names."""
    if isinstance(row, dict) and "_id" in row and "id" not in row:
        return {
            ("id" if key == "_id" else key): item for key, item in row.items()
        }
    return row


def table_rows(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """
    The rows as plain dictionaries that all have the same columns: an
    ObjectId is text, the stored `_id` is the column `id` (Python names for
    all rows), a field that a row lacks is None. (Arrow takes its
    columns from the first row only, and pandas and polars would otherwise
    differ from it.)
    """
    plain = [_python_names(_plain(row)) for row in rows]
    columns: dict[str, None] = {}
    for row in plain:
        columns.update(dict.fromkeys(row))
    return [{name: row.get(name) for name in columns} for row in plain]

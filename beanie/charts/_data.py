"""Reading the data of a chart: columns, numbers, the kind of the x values."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128

from beanie.charts._kinds import AxisKind
from beanie.charts._markup import clean
from beanie.exceptions import ChartError

Columns = dict[str, list[Any]]

_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_EPOCH = dt.datetime(1970, 1, 1)


def to_columns(data: Any) -> Columns:
    """
    The columns of the data: a list of dicts (the result of `to_list()`), a
    dict of lists, or a pandas, Polars or Arrow table.
    """
    if hasattr(data, "to_pydict"):  # Arrow Table
        return _lists(data.to_pydict())
    if hasattr(data, "to_dicts"):  # Polars DataFrame
        return _lists(data.to_dict(as_series=False))
    if hasattr(data, "to_dict") and hasattr(data, "columns"):  # pandas
        return _lists(data.to_dict(orient="list"))
    if isinstance(data, Mapping):
        return _lists(data)
    if isinstance(data, Sequence) and not isinstance(data, (str, bytes)):
        return _from_rows(data)
    raise ChartError(
        "the data of a chart is a list of dicts, a dict of lists, or a "
        f"pandas, Polars or Arrow table, not {type(data).__name__}",
        hint="Pass the rows of a query, for example the result of to_list(), or a pandas, Polars or Arrow table.",
    )


def _lists(mapping: Mapping[Any, Any]) -> Columns:
    columns = {str(key): _list(key, values) for key, values in mapping.items()}
    if len({len(values) for values in columns.values()}) > 1:
        raise ChartError(
            "the columns of the data have different lengths",
            hint="Make every list of the dict the same length.",
        )
    return columns


def _list(key: Any, values: Any) -> list[Any]:
    """One column as a list: a list, a tuple, an array or a Series. A number
    is not a column and a text is not cut into its letters."""
    if isinstance(values, (str, bytes, Mapping)) or not hasattr(
        values, "__iter__"
    ):
        raise ChartError(
            f"the column {clean(key, 80)!r} is not a list",
            hint="Give every column as a list of values, one per row.",
        )
    return list(values)


def _from_rows(rows: Sequence[Any]) -> Columns:
    names: dict[str, None] = {}  # a dict keeps the order and tests fast
    for row in rows:
        if not isinstance(row, Mapping):
            raise ChartError(
                "every row of the data must be a dict, "
                f"not {type(row).__name__}",
                hint="Pass a list of dicts, one for each row.",
            )
        for key in row:
            names.setdefault(str(key))
    return {name: [_get(row, name) for row in rows] for name in names}


def _get(row: Mapping[Any, Any], name: str) -> Any:
    if name in row:
        return row[name]
    for key, value in row.items():
        if str(key) == name:
            return value
    return None


def column(columns: Columns, name: str) -> list[Any]:
    """One column, or a ChartError that names it."""
    if not isinstance(name, str):
        raise ChartError(
            f"a column name must be a string, got {type(name).__name__}",
            hint="Pass a column name as text, for example 'revenue'.",
        )
    if name not in columns:
        known = ", ".join(clean(key, 40) for key in list(columns)[:12])
        raise ChartError(
            f"the column {clean(name, 80)!r} is not in the data "
            f"(columns: {known})",
            hint="Use a name of a column that the data has.",
        )
    return columns[name]


MAX_MAGNITUDE = 1e15
MIN_MAGNITUDE = (
    1e-6  # a smaller number (not zero) cannot be labeled on an axis
)


def _beyond(name: str) -> ChartError:
    return ChartError(
        f"the column {clean(name, 80)!r} holds a number beyond "
        f"{MAX_MAGNITUDE:.0e} or a nonzero number smaller than "
        f"{MIN_MAGNITUDE:.0e}; scale the data first",
        hint="Divide or multiply the column so its numbers fit the range, "
        "for example divide by 1000.",
    )


def numbers(values: Sequence[Any], name: str) -> list[float | None]:
    """
    The values as floats (int, float, Decimal or Decimal128). A missing value
    or NaN is None (a gap); an infinity, a text or a bool is a ChartError.
    """
    result: list[float | None] = []
    for value in values:
        if value is None:
            result.append(None)
            continue
        if isinstance(value, (bool, str, bytes)) or not _is_number(value):
            raise ChartError(
                f"the column {clean(name, 80)!r} holds "
                f"{clean(repr(value), 40)}, a chart needs numbers",
                hint="Convert the column to numbers in the query, or draw another column.",
            )
        try:
            number = float(
                value.to_decimal() if isinstance(value, Decimal128) else value
            )
        except OverflowError:
            raise _beyond(name) from None
        except ValueError:  # a signaling NaN
            raise ChartError(
                f"the column {clean(name, 80)!r} holds "
                f"{clean(repr(value), 40)}, a chart needs numbers",
                hint="Replace the value with a number or None.",
            ) from None
        if math.isnan(number):
            result.append(None)
        elif math.isinf(number):
            raise ChartError(
                f"the column {clean(name, 80)!r} holds an infinity",
                hint="Remove the rows with an infinity in this column first.",
            )
        elif abs(number) > MAX_MAGNITUDE or 0 < abs(number) < MIN_MAGNITUDE:
            raise _beyond(name)
        else:
            result.append(number)
    return result


def _is_number(value: Any) -> bool:
    if isinstance(value, (int, float, Decimal, Decimal128)):
        return True
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return not isinstance(value, (dt.date, dt.datetime))


def x_kind(values: Sequence[Any], name: str) -> AxisKind:
    """`time`, `number` or `category`."""
    if any(value is None for value in values):
        raise ChartError(
            f"the column {clean(name, 80)!r} has a missing value",
            hint="Remove or fill the rows with a missing value in this column first.",
        )
    if values and all(isinstance(v, dt.date) for v in values):
        return AxisKind.TIME
    if values and all(
        not isinstance(v, (bool, str, bytes)) and _is_number(v) for v in values
    ):
        return AxisKind.NUMBER
    return AxisKind.CATEGORY


def _to_utc_naive(value: dt.date | dt.datetime) -> dt.date | dt.datetime:
    """Normalize tz-aware datetimes to naive UTC; leave naive datetimes and dates as-is."""
    if isinstance(value, dt.datetime) and value.tzinfo is not None:
        return value.astimezone(dt.UTC).replace(tzinfo=None)
    return value


def timestamp(value: dt.date | dt.datetime) -> float:
    """Seconds since 1970, a date counted as midnight, a time zone as UTC."""
    normalized = _to_utc_naive(value)
    if isinstance(normalized, dt.datetime):
        return (normalized - _EPOCH).total_seconds()
    midnight = dt.datetime(normalized.year, normalized.month, normalized.day)
    return (midnight - _EPOCH).total_seconds()


def time_labels(
    values: Sequence[dt.date | dt.datetime],
) -> tuple[list[str], list[str]]:
    """
    The short labels (axis) and the long labels (tooltip) of time values, in
    English and the same on every machine.
    """
    normalized = [_to_utc_naive(v) for v in values]
    stamps = [timestamp(v) for v in normalized]
    span_days = (max(stamps) - min(stamps)) / 86400 if stamps else 0
    with_time = any(
        isinstance(v, dt.datetime) and (v.hour or v.minute or v.second)
        for v in normalized
    )
    short: list[str] = []
    full: list[str] = []
    for value in normalized:
        month = _MONTHS[value.month - 1]
        weekday = _DAYS[value.weekday()]
        clock = (
            f" {value.hour:02d}:{value.minute:02d}"
            if with_time and isinstance(value, dt.datetime)
            else ""
        )
        if span_days > 400:
            short.append(f"{month} {value.year}")
        else:
            short.append(f"{value.day:02d} {month}{clock}")
        full.append(f"{weekday} {value.day:02d} {month} {value.year}{clock}")
    return short, full

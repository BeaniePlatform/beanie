"""
`chart.bar`, `chart.line` and `chart.hist`: draw into the output of a cell
using the single `beanie.charts` engine.

The kernel validates every chart through `beanie.charts` and sends plain JSON
data (never HTML) to the panel, which draws the figure with `beanie.charts`.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from bson import Decimal128
from pydantic import BaseModel

from beanie import charts
from beanie._numbers import number_of
from beanie.charts import _data as chart_data
from beanie.exceptions import ChartError
from beanie.notebook._kernel import values as kernel_values
from beanie.notebook._kernel.values import Output

_SCRUBBED_OPTIONS = ("title", "subtitle", "accent", "color")
MAX_CELL_CHARTS = 50


def _scrub(text: str) -> str:
    scrubber = kernel_values.current_scrubber()
    return scrubber.text(text) if scrubber is not None else text


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) else value
    if isinstance(value, Decimal128):
        converted = float(value.to_decimal())
        return None if math.isnan(converted) else converted
    if isinstance(value, Decimal):
        converted = float(value)
        return None if math.isnan(converted) else converted
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    if isinstance(value, str):
        return _scrub(value)
    return _scrub(str(value))


def _json_columns(columns: Mapping[str, list[Any]]) -> dict[str, list[Any]]:
    return {
        _scrub(str(name)): [_json_value(item) for item in items]
        for name, items in columns.items()
    }


def _scrub_options(options: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in options.items():
        if value is None:
            continue
        if key in _SCRUBBED_OPTIONS and isinstance(value, str):
            cleaned[key] = _scrub(value)
        elif isinstance(value, tuple):
            cleaned[key] = list(value)
        else:
            cleaned[key] = value
    return cleaned


def _is_rows_sequence(data: Any) -> bool:
    return (
        isinstance(data, Sequence)
        and not isinstance(data, str | bytes)
        and len(data) > 0
        and all(isinstance(item, BaseModel | Mapping) for item in data)
    )


def _is_column_mapping(data: Any) -> bool:
    return (
        isinstance(data, Mapping)
        and len(data) > 0
        and all(
            isinstance(v, Sequence) and not isinstance(v, str | bytes)
            for v in data.values()
        )
    )


def _prepare_xy(
    data: Any,
    x: str | None,
    y: str | Sequence[str] | None,
) -> tuple[dict[str, list[Any]], str, str | Sequence[str]]:
    """Turn cell sugar (dict, list of numbers, rows, models, DataFrames) into
    `(columns, x, y)` for `beanie.charts.bar` / `beanie.charts.line`."""
    if isinstance(data, Mapping) and not _is_column_mapping(data):
        if x is not None or y is not None:
            raise ChartError(
                "x and y name fields of rows; a dict or a list of numbers "
                "does not take them: chart.bar(data)",
                hint="Pass only the data, for example chart.bar(data).",
            )
        return (
            {
                "label": [_scrub(str(k)) for k in data],
                "value": list(data.values()),
            },
            "label",
            "value",
        )
    if (
        isinstance(data, Sequence)
        and not isinstance(data, str | bytes)
        and not _is_rows_sequence(data)
    ):
        if x is not None or y is not None:
            raise ChartError(
                "x and y name fields of rows; a dict or a list of numbers "
                "does not take them: chart.bar(data)",
                hint="Pass only the data, for example chart.bar(data).",
            )
        return (
            {
                "label": [str(i) for i in range(len(data))],
                "value": list(data),
            },
            "label",
            "value",
        )
    if _is_rows_sequence(data):
        rows = [kernel_values._row(item) for item in data]
        if any(row is None for row in rows):
            raise ChartError(
                "a row could not be turned into chart data",
                hint="Pass plain dicts or serializable models.",
            )
        columns = chart_data.to_columns(rows)
    elif (
        _is_column_mapping(data)
        or hasattr(data, "to_dict")
        or hasattr(data, "to_pydict")
    ):
        columns = chart_data.to_columns(data)
    else:
        raise ChartError(
            "give a dict of label to number, a list of rows, a table or a "
            f"list of numbers, not a {type(data).__name__}",
            hint="Pass a dict of label to number, a list of rows, a table or a list of numbers.",
        )
    names = list(columns)
    if x is not None and not isinstance(x, str):
        raise ChartError(
            f"x must be a column name string, got {type(x).__name__}",
            hint="Pass a column name as text, for example x='day'.",
        )
    if (
        y is not None
        and not isinstance(y, str)
        and not (
            isinstance(y, Sequence)
            and not isinstance(y, bytes)
            and all(isinstance(name, str) for name in y)
        )
    ):
        raise ChartError(
            "y must be a column name string or a list of column names, "
            f"got {type(y).__name__}",
            hint="Pass a column name as text, for example y='revenue'.",
        )
    picked_x = x if x is not None else (names[0] if names else None)
    picked_y: str | Sequence[str] | None = y
    if picked_y is None and picked_x is not None:
        picked_y = next(
            (
                name
                for name in names
                if name != picked_x
                and columns[name]
                and number_of(columns[name][0]) is not None
            ),
            None,
        )
    if picked_x is None or picked_y is None:
        raise ChartError(
            "say which fields to draw: chart.bar(rows, x='a', y='b')",
            hint="Name the fields, for example chart.bar(rows, x='a', y='b').",
        )
    return columns, picked_x, picked_y


def _prepare_hist(values: Any) -> dict[str, list[Any]]:
    method = getattr(values, "to_list", None) or getattr(
        values, "tolist", None
    )
    items: Any = method() if callable(method) else values
    if isinstance(items, str | bytes):
        raise ChartError(
            f"give a list of numbers, not a {type(values).__name__}",
            hint="Pass a list or column of numbers, for example chart.hist([1, 2, 3]).",
        )
    try:
        seq = list(items)
    except TypeError:
        raise ChartError(
            f"give a list of numbers, not a {type(values).__name__}",
            hint="Pass a list or column of numbers, for example chart.hist([1, 2, 3]).",
        ) from None
    return {"value": seq}


class Chart:
    """The `chart` helper of a notebook cell, backed by `beanie.charts`."""

    def __init__(self) -> None:
        self.sink: list[Output] = []

    def _record(
        self,
        kind: str,
        columns: Mapping[str, list[Any]],
        x: str,
        y: str | Sequence[str] | None,
        options: dict[str, Any],
    ) -> None:
        if len(self.sink) >= MAX_CELL_CHARTS:
            raise ChartError(
                f"a cell can produce at most {MAX_CELL_CHARTS} outputs",
                hint="Split the charts across multiple cells or combine "
                "series into one chart.",
            )
        item: Output = {
            "type": "chart",
            "kind": kind,
            "x": _scrub(x),
            "columns": _json_columns(columns),
            "options": _scrub_options(options),
        }
        if y is not None:
            item["y"] = (
                _scrub(y) if isinstance(y, str) else [_scrub(n) for n in y]
            )
        self.sink.append(item)

    def bar(
        self,
        data: Any,
        x: str | None = None,
        y: str | Sequence[str] | None = None,
        **options: Any,
    ) -> None:
        """Bars from a dict {label: number}, rows, a table or numbers."""
        columns, col_x, col_y = _prepare_xy(data, x, y)
        charts.bar(columns, col_x, col_y, **options)
        self._record("bar", columns, col_x, col_y, options)

    def line(
        self,
        data: Any,
        x: str | None = None,
        y: str | Sequence[str] | None = None,
        **options: Any,
    ) -> None:
        """A line chart backed by `beanie.charts.line`."""
        columns, col_x, col_y = _prepare_xy(data, x, y)
        charts.line(columns, col_x, col_y, **options)
        self._record("line", columns, col_x, col_y, options)

    def hist(
        self,
        values: Any,
        bins: int = 10,
        **options: Any,
    ) -> None:
        """A histogram backed by `beanie.charts.histogram`."""
        columns = _prepare_hist(values)
        charts.histogram(columns, "value", bins=bins, **options)
        self._record("hist", columns, "value", None, {"bins": bins, **options})

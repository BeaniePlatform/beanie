"""Heatmap: a grid of cells, one number per cell, a one-hue ramp for size."""

from __future__ import annotations

import math
from typing import Any

from beanie.charts import _data as data_
from beanie.charts import _frame as frame
from beanie.charts import _markup as mk
from beanie.charts import _parts as parts
from beanie.charts import _series as ser
from beanie.charts._chart import Chart
from beanie.charts._kinds import ChartKind
from beanie.charts._scale import value_decimals
from beanie.charts._tokens import (
    MAX_CATEGORIES,
    MAX_CELLS,
    MAX_NAME,
    MAX_TIP,
    RAMP_LIGHT,
)
from beanie.exceptions import ChartError

_STEPS = len(RAMP_LIGHT)
_LABEL_CHARS = 22
_MIN_CELL = 3.0


def build(
    data: Any,
    x: str,
    y: str,
    value: str,
    *,
    title: str | None,
    subtitle: str | None,
    width: int,
    height: int,
) -> Chart:
    ser.check_size(width, height)
    columns = data_.to_columns(data)
    xs = data_.column(columns, x)
    ys = data_.column(columns, y)
    numbers = data_.numbers(data_.column(columns, value), value)
    cols: list[str] = []
    rows: list[str] = []
    cells: dict[tuple[str, str], float | None] = {}
    for x_value, y_value, number in zip(xs, ys, numbers, strict=True):
        col = mk.plain("" if x_value is None else x_value)
        row = mk.plain("" if y_value is None else y_value)
        if (row, col) in cells:
            raise ChartError(
                f"the cell {mk.clean(row, 30)!r} / {mk.clean(col, 30)!r} "
                "appears twice; group the data first",
                hint="Group the data in the query so each pair of x and y has one row.",
            )
        if col not in cols:
            cols.append(col)
        if row not in rows:
            rows.append(row)
        cells[row, col] = number
    present = [v for v in cells.values() if v is not None]
    if not present:
        raise ChartError(
            "there are no numbers to draw",
            hint="Give at least one row with a number in the value column.",
        )
    if len(cols) > MAX_CATEGORIES or len(rows) > MAX_CATEGORIES:
        raise ChartError(
            f"a heatmap shows at most {MAX_CATEGORIES} rows and "
            f"{MAX_CATEGORIES} columns",
            hint="Group the data in the query to fewer rows and columns.",
        )
    if len(cols) * len(rows) > MAX_CELLS:
        raise ChartError(
            f"a heatmap shows at most {MAX_CELLS} cells, the data has "
            f"{len(cols) * len(rows)}; group it in the query first",
            hint="Group the data in the query to fewer cells.",
        )
    low, high = min(present), max(present)
    decimals = value_decimals([present])

    # -- layout -----------------------------------------------------------
    labels = [mk.clean(r, _LABEL_CHARS) for r in rows]
    left = min(
        220.0,
        max(56.0, 16 + parts.estimate_width(max(labels, key=len), 12) + 8),
    )
    head, cursor = parts.header(title, subtitle, left)
    scale_top = cursor + 14
    top = scale_top + 26
    layout = frame.plot_layout(
        width,
        height,
        left,
        top,
        width - 24.0,
        height - 44.0,
        message="the chart is too small for its title",
        hint="Give a larger width or height, or drop the title.",
    )
    cell_w = (layout.x1 - layout.x0) / len(cols)
    cell_h = (layout.y1 - layout.y0) / len(rows)
    if cell_w < _MIN_CELL or cell_h < _MIN_CELL:
        raise ChartError(
            "the cells are too small, use a larger chart",
            hint="Draw a larger chart or fewer rows and columns.",
        )
    gap = 2.0 if min(cell_w, cell_h) >= 8 else 0.0

    def step_of(number: float) -> int:
        if high == low:
            return _STEPS // 2
        return min(_STEPS - 1, int((number - low) / (high - low) * _STEPS))

    marks = []
    for r, row in enumerate(rows):
        for c, col in enumerate(cols):
            number = cells.get((row, col))
            if number is None:
                continue
            marks.append(
                mk.element(
                    "rect",
                    {
                        "class_": "bc-cell",
                        "data-r": r,
                        "data-c": c,
                        "data-tip": mk.clean(
                            f"{row} / {col}: {number:.{decimals}f}", MAX_TIP
                        ),
                        "x": layout.x0 + c * cell_w + gap / 2,
                        "y": layout.y0 + r * cell_h + gap / 2,
                        "width": cell_w - gap,
                        "height": cell_h - gap,
                        "rx": 3 if gap else 0,
                        "fill": parts.color(f"seq-{step_of(number) + 1}"),
                    },
                )
            )

    row_step = max(1, math.ceil(14 / cell_h))
    col_step = max(1, math.ceil(64 / cell_w))
    row_labels = "".join(
        parts.label(
            layout.x0 - 8,
            layout.y0 + (r + 0.5) * cell_h + 4,
            row,
            anchor="end",
            limit=_LABEL_CHARS,
            class_="bc-yt",
        )
        for r, row in enumerate(rows)
        if r % row_step == 0
    )
    col_labels = "".join(
        parts.label(
            layout.x0 + (c + 0.5) * cell_w,
            layout.y1 + 22,
            col,
            anchor="middle",
            limit=14,
            class_="bc-xt",
        )
        for c, col in enumerate(cols)
        if c % col_step == 0
    )
    body = [
        frame.background(width, height),
        head,
        _scale(left, scale_top, low, high, decimals),
        mk.element("g", {"class_": "bc-yaxis"}, row_labels),
        mk.element("g", {"class_": "bc-xaxis"}, col_labels),
        mk.element("g", {"class_": "bc-cells"}, "".join(marks)),
        frame.hit_area(layout),
    ]
    spec = {
        "v": 1,
        "type": ChartKind.HEATMAP,
        "w": width,
        "h": height,
        "cells": {
            "rows": [mk.clean(row, MAX_NAME) for row in rows],
            "cols": [mk.clean(col, MAX_NAME) for col in cols],
            "values": [
                [cells.get((row, col)) for col in cols] for row in rows
            ],
            "min": low,
            "max": high,
        },
    }
    return Chart(
        kind=ChartKind.HEATMAP,
        title=title or "",
        description=(
            f"Heatmap of {mk.clean(value, 40)}, {len(rows)} rows by "
            f"{len(cols)} columns, from {low:.{decimals}f} to "
            f"{high:.{decimals}f}."
        ),
        width=width,
        height=height,
        body="".join(body),
        spec=spec,
        table=_table(title, x, y, rows, cols, cells, decimals),
    )


def _scale(
    left: float, top: float, low: float, high: float, decimals: int
) -> str:
    """The key of the ramp: the smallest number, seven swatches, the largest."""
    low_text = f"{low:.{decimals}f}"
    x = left + parts.estimate_width(low_text, 12) + 8
    swatches = "".join(
        mk.element(
            "rect",
            {
                "x": x + i * 18,
                "y": top - 6,
                "width": 18,
                "height": 12,
                "fill": parts.color(f"seq-{i + 1}"),
            },
        )
        for i in range(_STEPS)
    )
    return mk.element(
        "g",
        {"class_": "bc-scale"},
        parts.label(left, top + 4, low_text)
        + swatches
        + parts.label(x + _STEPS * 18 + 8, top + 4, f"{high:.{decimals}f}"),
    )


def _table(
    title: str | None,
    x: str,
    y: str,
    rows: list[str],
    cols: list[str],
    cells: dict[tuple[str, str], float | None],
    decimals: int,
) -> str:
    """The numbers as a table. The longer side runs down, so a table never
    has many columns (a phone shows it without a sideways scroll)."""
    corner = y
    if len(cols) > len(rows):
        rows, cols = cols, rows
        cells = {(col, row): value for (row, col), value in cells.items()}
        corner = x
    head = "".join(
        mk.element("th", {"scope": "col"}, mk.text(name, MAX_NAME))
        for name in [corner, *cols]
    )
    body = []
    for row in rows:
        values = []
        for col in cols:
            number = cells.get((row, col))
            values.append(
                mk.element(
                    "td",
                    {},
                    ""
                    if number is None
                    else mk.text(f"{number:.{decimals}f}"),
                )
            )
        body.append(
            mk.element(
                "tr",
                {},
                mk.element("th", {"scope": "row"}, mk.text(row, MAX_NAME))
                + "".join(values),
            )
        )
    return mk.element(
        "details",
        {"class_": "bc-table"},
        mk.element("summary", {}, "Table")
        + mk.element(
            "table",
            {},
            mk.element("caption", {}, mk.text(title or "Chart data"))
            + mk.element("thead", {}, mk.element("tr", {}, head))
            + mk.element("tbody", {}, "".join(body)),
        ),
    )

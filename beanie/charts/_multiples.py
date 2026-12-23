"""Small multiples: the same chart for every value of a column, one scale."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from beanie.charts import _data as data_
from beanie.charts import _dots
from beanie.charts import _frame as frame
from beanie.charts import _markup as mk
from beanie.charts import _parts as parts
from beanie.charts import _series as ser
from beanie.charts._chart import Chart
from beanie.charts._kinds import AxisFloor, ChartKind, SeriesRole, StackMode
from beanie.charts._scale import (
    Axis,
    Scale,
    decimals_of,
    linear,
    nice_axis,
    value_decimals,
)
from beanie.charts._tokens import (
    MAX_CATEGORIES,
    MAX_DOTS,
    MAX_NAME,
    MAX_SERIES,
)
from beanie.exceptions import ChartError

# the kinds of the panels
PANELS = frozenset({ChartKind.LINE, ChartKind.AREA, ChartKind.BAR})
MAX_PANELS = 36
_MAX_TOTAL_DOTS = 3000
_NOTE = {
    ChartKind.LINE: "lines",
    ChartKind.AREA: "lines",
    ChartKind.BAR: "bars",
}
_GAP_X = 20.0
_GAP_Y = 12.0
_TITLE_ROOM = 22.0
_LABEL_ROOM = 24.0


def build(
    data: Any,
    x: str,
    y: str | Sequence[str],
    by: str,
    *,
    kind: ChartKind,
    color: str | None,
    accent: str | None,
    title: str | None,
    subtitle: str | None,
    width: int,
    height: int,
    point_size: float | None = None,
) -> Chart:
    point_size = _dots.check_point_size(point_size)
    if not isinstance(kind, ChartKind) or kind not in PANELS:
        raise ChartError(
            f"kind is a panel kind, not {mk.clean(str(kind), 20)!r}",
            hint="Pass kind=ChartKind.LINE, kind=ChartKind.AREA or "
            "kind=ChartKind.BAR.",
        )
    ser.check_size(width, height)
    columns = data_.to_columns(data)
    keys = [
        mk.plain("" if v is None else v) for v in data_.column(columns, by)
    ]
    panels = list(dict.fromkeys(keys))
    if len(panels) > MAX_PANELS:
        raise ChartError(
            f"a chart shows at most {MAX_PANELS} panels, the data has "
            f"{len(panels)}; group or cut it in the query first",
            hint="Group or cut the data in the query, then draw the result.",
        )
    if color is not None:
        _check_colors(columns, color)

    # -- the data of every panel on one x axis and one list of series -------
    shared = ser.split_series(
        _subset(columns, _first_of_each_x(columns, x)), x, y, color
    )[0]
    split = [
        ser.split_series(
            _subset(
                columns, [i for i, key in enumerate(keys) if key == panel]
            ),
            x,
            y,
            color,
        )
        for panel in panels
    ]
    if any(axis.kind != shared.kind for axis, _ in split):
        raise ChartError(
            "the x column has different kinds of values in different panels",
            hint="Make the x column hold one kind of value: all dates, all numbers or all text.",
        )
    names = (
        [name for name, _ in split[0][1]]
        if color is None
        else _color_names(columns, color)
    )
    picked = ser.pick_tokens(names, accent)
    panel_series = []
    for _, named in split:
        by_name = dict(named)
        panel_series.append(
            [
                parts.Series(
                    name,
                    token,
                    role,
                    [by_name.get(name, {}).get(key) for key in shared.keys],
                )
                for name, (token, role) in zip(names, picked, strict=True)
            ]
        )
    count = len(shared.keys)
    if kind is ChartKind.BAR and count > MAX_CATEGORIES:
        raise ChartError(
            f"a chart shows at most {MAX_CATEGORIES} bars per series, the "
            f"data has {count}; group or cut it in the query first",
            hint="Group or cut the data in the query, then draw the result.",
        )
    flat = [
        v
        for group in panel_series
        for s in group
        for v in s.values
        if v is not None
    ]
    if not flat:
        raise ChartError(
            "there are no numbers to draw",
            hint="Give at least one row with a number in the y column.",
        )

    # -- the shared value scale ---------------------------------------------
    low, high = min(flat), max(flat)
    floor = (
        AxisFloor.ZERO if kind is ChartKind.BAR or low >= 0 else AxisFloor.DATA
    )
    axis = nice_axis(low, high, floor)
    tooltip_decimals = value_decimals([flat])
    axis_decimals = decimals_of(axis.step)

    # -- the layout: a grid of panels ---------------------------------------
    tick_text = [f"{t:.{axis_decimals}f}" for t in axis.ticks]
    label_room = max(
        36.0, parts.estimate_width(max(tick_text, key=len), 12) + 14
    )
    head, legend_markup, top = frame.header_and_legend(
        panel_series[0], title, subtitle, 24.0, width
    )
    boxes = _boxes(len(panels), width, height, top, label_room)
    layouts = [parts.Layout(width, height, *box) for box in boxes]
    if any(
        lay.x1 - lay.x0 < _MIN_PLOT_WIDTH or lay.y1 - lay.y0 < 50
        for lay in layouts
    ):
        raise ChartError(
            "the panels are too small: use fewer panels, or a larger width "
            "and height",
            hint="Give a larger width and height, or use fewer panels.",
        )

    # -- the positions and the spec -----------------------------------------
    positions = [
        _bar_centers(count, lay)
        if kind is ChartKind.BAR
        else frame.x_positions(shared, lay)
        for lay in layouts
    ]
    spec = {
        "v": 1,
        "type": ChartKind.MULTIPLES,
        "kind": kind,
        "w": width,
        "h": height,
        "y": {
            "min": axis.minimum,
            "max": axis.maximum,
            "floor": floor,
            "fmt": {"d": tooltip_decimals, "p": "", "s": ""},
        },
        "stack": StackMode.NONE,
        "panels": [
            {
                "title": mk.clean(panel, MAX_NAME),
                "plot": frame.plot_box(lay),
                "x": {
                    "kind": shared.kind,
                    "px": [round(p, 2) for p in px],
                    "labels": shared.labels,
                    "tips": shared.tips,
                },
                "series": [
                    {
                        "name": mk.clean(s.name, MAX_NAME),
                        "role": s.role,
                        "color": s.token,
                        "values": [
                            None if v is None else round(v, 6)
                            for v in s.values
                        ],
                    }
                    for s in group
                ],
            }
            for panel, lay, px, group in zip(
                panels, layouts, positions, panel_series, strict=True
            )
        ],
    }

    body = [
        frame.background(width, height),
        head,
        legend_markup,
    ]
    dots = len(panels) * len(names) * count <= _MAX_TOTAL_DOTS
    for index, (panel, lay, px, group) in enumerate(
        zip(panels, layouts, positions, panel_series, strict=True)
    ):
        body.append(
            _panel(
                index,
                panel,
                lay,
                px,
                group,
                shared,
                axis,
                axis_decimals,
                kind,
                dots,
                point_size,
            )
        )
    body.append(
        frame.scale_note(
            width - 24.0,
            subtitle,
            f"Scale follows the visible {_NOTE[kind]}",
        )
    )
    series_names = [mk.clean(n, MAX_NAME) for n in names]
    table_series = [
        parts.Series(
            panel if len(names) == 1 else f"{panel} / {s.name}",
            s.token,
            s.role,
            s.values,
        )
        for panel, group in zip(panels, panel_series, strict=True)
        for s in group
    ]
    return Chart(
        kind=ChartKind.MULTIPLES,
        title=title or "",
        description=(
            f"Small multiples, {len(panels)} panels, {len(names)} series "
            f"({', '.join(series_names)}), {count} "
            f"{'bars' if kind is ChartKind.BAR else 'points'}, from {shared.tips[0]} "
            f"to {shared.tips[-1]}."
        ),
        width=width,
        height=height,
        body="".join(body),
        spec=spec,
        table=parts.table(
            title or "Chart data",
            x,
            shared.tips,
            table_series,
            tooltip_decimals,
            "",
            "",
        ),
    )


# -- the data -------------------------------------------------------------


def _subset(columns: data_.Columns, rows: Sequence[int]) -> data_.Columns:
    return {
        name: [values[i] for i in rows] for name, values in columns.items()
    }


def _first_of_each_x(columns: data_.Columns, x: str) -> list[int]:
    seen: set[tuple[str, str]] = set()
    rows = []
    for index, value in enumerate(data_.column(columns, x)):
        marker = (type(value).__name__, str(value))
        if marker not in seen:
            seen.add(marker)
            rows.append(index)
    return rows


def _color_names(columns: data_.Columns, color: str) -> list[str]:
    return list(
        dict.fromkeys(
            mk.plain("" if v is None else v)
            for v in data_.column(columns, color)
        )
    )


def _check_colors(columns: data_.Columns, color: str) -> None:
    found = _color_names(columns, color)
    if len(found) > MAX_SERIES:
        raise ChartError(
            f"a chart shows at most {MAX_SERIES} series, the column "
            f"{mk.clean(color, 40)!r} has {len(found)} values",
            hint="Filter the color column in the query to fewer values.",
        )


# -- the layout -----------------------------------------------------------


_MIN_PLOT_WIDTH = (
    60.0  # the narrowest plot of a panel (the check below uses it too)
)


def _boxes(
    count: int, width: int, height: int, top: float, label_room: float
) -> list[tuple[float, float, float, float]]:
    """The plot box (x0, y0, x1, y1) of every panel, row by row."""
    columns = count if count <= 4 else math.ceil(math.sqrt(count))
    # on a narrow chart use fewer columns, so a panel keeps room to be read
    room = label_room + _MIN_PLOT_WIDTH + _GAP_X
    columns = max(1, min(columns, int((width - 48.0 + _GAP_X) // room)))
    rows = math.ceil(count / columns)
    cell_width = (width - 48.0 - (columns - 1) * _GAP_X) / columns
    cell_height = (height - top - 12.0 - (rows - 1) * _GAP_Y) / rows
    boxes = []
    for index in range(count):
        row, column = divmod(index, columns)
        left = 24.0 + column * (cell_width + _GAP_X)
        upper = top + row * (cell_height + _GAP_Y)
        boxes.append(
            (
                left + label_room,
                upper + _TITLE_ROOM,
                left + cell_width,
                upper + cell_height - _LABEL_ROOM,
            )
        )
    return boxes


def _bar_centers(count: int, layout: parts.Layout) -> list[float]:
    band = (layout.x1 - layout.x0) / count
    return [layout.x0 + band * (i + 0.5) for i in range(count)]


def _ticks(
    px: Sequence[float], labels: Sequence[str], layout: parts.Layout
) -> list[tuple[float, str]]:
    """The first, the last and, when there is room, the middle label."""
    count = len(px)
    picked = [0] if count == 1 else [0, count - 1]
    if count > 2 and layout.x1 - layout.x0 >= 220:
        picked.insert(1, count // 2)
    return [(px[i], labels[i]) for i in picked]


# -- the marks --------------------------------------------------------------


def _panel(
    index: int,
    panel: str,
    layout: parts.Layout,
    px: Sequence[float],
    group: Sequence[parts.Series],
    shared: ser.XAxisData,
    axis: Axis,
    axis_decimals: int,
    kind: ChartKind,
    dots: bool,
    point_size: float | None = None,
) -> str:
    y_of = linear(axis.minimum, axis.maximum, layout.y1, layout.y0)
    grid, yaxis = parts.value_axis(
        axis, y_of, layout, axis_decimals, "", "", extra={"data-p": index}
    )
    marks = "".join(
        _series_marks(
            index, kind, k, s, len(group), px, y_of, layout, dots, point_size
        )
        for k, s in enumerate(group)
    )
    return "".join(
        [
            parts.label(
                layout.x0,
                layout.y0 - 8,
                panel,
                size=13,
                weight=700,
                fill="ink",
                limit=MAX_NAME,
                class_="bc-panel-title",
            ),
            grid,
            yaxis,
            parts.x_axis(_ticks(px, shared.labels, layout), layout),
            marks,
            frame.crosshair(layout, panel=index),
            frame.hit_area(
                layout,
                aria_label=f"{mk.clean(panel, 40)}, use the arrow keys",
                panel=index,
            ),
        ]
    )


def _series_marks(
    panel: int,
    kind: ChartKind,
    k: int,
    s: parts.Series,
    per_group: int,
    px: Sequence[float],
    y_of: Scale,
    layout: parts.Layout,
    dots: bool,
    point_size: float | None = None,
) -> str:
    stroke = parts.color(s.token)
    base = min(max(y_of(0.0), layout.y0), layout.y1)
    if kind is ChartKind.BAR:
        count = len(px)
        band = (layout.x1 - layout.x0) / count
        group = min(band * 0.72, 40.0 * per_group)
        thickness = group / per_group
        rects = []
        for i, value in enumerate(s.values):
            if value is None:
                continue
            first, second = sorted((base, y_of(value)))
            rects.append(
                mk.element(
                    "rect",
                    {
                        "class_": "bc-bar",
                        "data-s": k,
                        "data-p": panel,
                        "data-i": i,
                        "x": px[i] - group / 2 + k * thickness,
                        "y": first,
                        "width": thickness,
                        "height": second - first,
                        "rx": 2,
                        "fill": stroke,
                    },
                )
            )
        return mk.element(
            "g",
            {"class_": "bc-s", "data-s": k, "data-p": panel},
            "".join(rects),
        )
    points = [
        None if v is None else (px[i], y_of(v)) for i, v in enumerate(s.values)
    ]
    line = mk.element(
        "path",
        {
            "class_": "bc-line",
            "data-s": k,
            "data-p": panel,
            "d": frame.line_path(
                points, base if kind is ChartKind.AREA else None
            ),
            "fill": stroke if kind is ChartKind.AREA else "none",
            "fill-opacity": 0.18 if kind is ChartKind.AREA else None,
            "stroke": stroke,
            "stroke-width": 1.2 if s.role is SeriesRole.CONTEXT else 2,
            "stroke-linecap": "round",
            "stroke-linejoin": "round",
        },
    )
    circles = ""
    if dots and len(px) <= MAX_DOTS:
        radius = point_size or _dots.panel_radius(
            len(px), layout.x1 - layout.x0
        )
        circles = "".join(
            mk.element(
                "circle",
                {
                    "class_": "bc-dot",
                    "data-s": k,
                    "data-p": panel,
                    "data-i": i,
                    "data-keep": s.role is SeriesRole.CONTEXT,
                    "cx": p[0],
                    "cy": p[1],
                    "r": radius,
                    "fill": stroke,
                    "stroke": parts.color("surface"),
                    "stroke-width": 1.5,
                },
            )
            for i, p in enumerate(points)
            if p is not None
        )
    return mk.element(
        "g",
        {"class_": "bc-s", "data-s": k, "data-p": panel},
        line + circles,
    )

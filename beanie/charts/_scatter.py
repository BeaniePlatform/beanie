"""Scatter and bubble charts: two numbers per point, a size for a bubble."""

from __future__ import annotations

import math
from typing import Any

from beanie.charts import _data as data_
from beanie.charts import _dots
from beanie.charts import _frame as frame
from beanie.charts import _markup as mk
from beanie.charts import _parts as parts
from beanie.charts import _series as ser
from beanie.charts._chart import Chart, chart_id
from beanie.charts._kinds import AxisFloor, ChartKind
from beanie.charts._scale import (
    decimals_of,
    linear,
    nice_axis,
    value_decimals,
)
from beanie.charts._tokens import MAX_NAME, MAX_POINTS, MAX_TIP
from beanie.exceptions import ChartError

MAX_GROUPS = 3
_MIN_RADIUS = 2.0
_MAX_RADIUS = 18.0


def build(
    data: Any,
    x: str,
    y: str,
    *,
    color: str | None,
    size: str | None,
    point_size: float | None = None,
    title: str | None,
    subtitle: str | None,
    width: int,
    height: int,
) -> Chart:
    ser.check_size(width, height)
    point_size = _dots.check_point_size(point_size)
    if size is not None and point_size is not None:
        raise ChartError(
            "point_size does not apply to a bubble chart: the column given "
            "as size sets the radius of a bubble",
            hint="Remove point_size, or remove size to draw plain points.",
        )
    columns = data_.to_columns(data)
    xs = data_.numbers(data_.column(columns, x), x)
    ys = data_.numbers(data_.column(columns, y), y)
    sizes = (
        data_.numbers(data_.column(columns, size), size)
        if size is not None
        else [1.0] * len(xs)
    )
    groups = (
        [
            mk.plain("" if g is None else g)
            for g in data_.column(columns, color)
        ]
        if color is not None
        else [mk.plain(y)] * len(xs)
    )
    order: list[str] = []
    points: dict[str, list[tuple[float, float, float]]] = {}
    for group, px_, py_, ps_ in zip(groups, xs, ys, sizes, strict=True):
        if px_ is None or py_ is None or ps_ is None:
            continue
        if size is not None and ps_ < 0:
            raise ChartError(
                "size needs numbers at or above zero",
                hint="Remove the negative numbers from the size column first.",
            )
        if group not in points:
            order.append(group)
            points[group] = []
        points[group].append((px_, py_, ps_))
    if not order:
        raise ChartError(
            "there are no numbers to draw",
            hint="Give at least one row with numbers in the x and y columns.",
        )
    if len(order) > MAX_GROUPS:
        raise ChartError(
            f"a scatter chart shows at most {MAX_GROUPS} groups, the column "
            "has more; filter it in the query first",
            hint="Filter the color column in the query to fewer values.",
        )
    for group in order:
        if len(points[group]) > MAX_POINTS:
            raise ChartError(
                f"a chart shows at most {MAX_POINTS} points per series, a "
                "group has more; sample it in the query first",
                hint="Sample the data in the query, then draw the result.",
            )

    kind = ChartKind.BUBBLE if size is not None else ChartKind.SCATTER
    picked = ser.pick_tokens(order, None)
    series = [
        parts.Series(name, token, role, [])
        for name, (token, role) in zip(order, picked, strict=True)
    ]
    every = [p for group in order for p in points[group]]
    x_axis = nice_axis(
        min(p[0] for p in every), max(p[0] for p in every), AxisFloor.DATA
    )
    y_axis = nice_axis(
        min(p[1] for p in every), max(p[1] for p in every), AxisFloor.DATA
    )
    x_decimals = decimals_of(x_axis.step)
    y_decimals = decimals_of(y_axis.step)
    tip_x = value_decimals([[p[0] for p in every]])
    tip_y = value_decimals([[p[1] for p in every]])
    tip_s = value_decimals([[p[2] for p in every]])

    # -- layout -----------------------------------------------------------
    tick_text = [f"{t:.{y_decimals}f}" for t in y_axis.ticks]
    left = max(
        56.0, 16 + parts.estimate_width(max(tick_text, key=len), 12) + 8
    )
    head, legend_markup, top = frame.header_and_legend(
        series, title, subtitle, left, width
    )
    layout = frame.plot_layout(
        width, height, left, top, width - 24.0, height - 44.0
    )

    # keep the biggest mark inside the plot, even at the edge of an axis
    pad = (
        _MAX_RADIUS + 2
        if size is not None
        else max(_dots.SCATTER_HIGH, point_size or 0.0) * _dots.HOVER_GROWTH
        + 2
    )
    x_of = linear(
        x_axis.minimum, x_axis.maximum, layout.x0 + pad, layout.x1 - pad
    )
    y_of = linear(
        y_axis.minimum, y_axis.maximum, layout.y1 - pad, layout.y0 + pad
    )
    high_size = max(p[2] for p in every)
    plain_radius = point_size or _dots.scatter_radius(
        len(every), layout.x1 - layout.x0, layout.y1 - layout.y0
    )

    def radius(value: float) -> float:
        """The area of a bubble follows the size (never below the least radius)."""
        if kind is ChartKind.SCATTER:
            return plain_radius
        if high_size == 0:
            return _MIN_RADIUS
        return max(_MIN_RADIUS, _MAX_RADIUS * math.sqrt(value / high_size))

    spec_series = []
    groups_markup = []
    for index, group in enumerate(order):
        token = series[index].token
        dots = []
        for number, (px_, py_, ps_) in enumerate(points[group]):
            text = f"{group}: {x} {px_:.{tip_x}f}, {y} {py_:.{tip_y}f}" + (
                f", {size} {ps_:.{tip_s}f}" if size is not None else ""
            )
            dots.append(
                mk.element(
                    "circle",
                    {
                        "class_": "bc-dot",
                        "data-s": index,
                        "data-i": number,
                        # the stylesheet hides a dot that is not kept; here
                        # the dots are the chart itself
                        "data-keep": True,
                        "data-tip": mk.clean(text, MAX_TIP),
                        "cx": x_of(px_),
                        "cy": y_of(py_),
                        "r": radius(ps_),
                        "fill": parts.color(token),
                        "fill-opacity": 0.65
                        if kind is ChartKind.BUBBLE
                        else None,
                        "stroke": parts.color("surface"),
                        "stroke-width": 1.5,
                    },
                )
            )
        groups_markup.append(
            mk.element("g", {"class_": "bc-s", "data-s": index}, "".join(dots))
        )
        entry: dict[str, Any] = {
            "name": mk.clean(group, MAX_NAME),
            "role": series[index].role,
            "color": token,
            "x": [round(p[0], 6) for p in points[group]],
            "y": [round(p[1], 6) for p in points[group]],
        }
        if size is not None:
            entry["size"] = [round(p[2], 6) for p in points[group]]
        spec_series.append(entry)

    spec = {
        "v": 1,
        "type": kind,
        "w": width,
        "h": height,
        "plot": frame.plot_box(layout),
        "pad": pad,
        "x": {"min": x_axis.minimum, "max": x_axis.maximum},
        "y": {
            "min": y_axis.minimum,
            "max": y_axis.maximum,
            "floor": AxisFloor.DATA,
            "fmt": {"d": tip_y, "p": "", "s": ""},
        },
        "series": spec_series,
    }
    figure_id = chart_id(spec)
    clip = f"{figure_id}-c"
    grid, yaxis = parts.value_axis(y_axis, y_of, layout, y_decimals, "", "")
    xticks = [(x_of(t), f"{t:.{x_decimals}f}") for t in x_axis.ticks]
    body = [
        frame.background(width, height),
        head,
        legend_markup,
        grid,
        yaxis,
        parts.x_axis(xticks, layout),
        mk.element(
            "g",
            {"class_": "bc-plot", "clip-path": f"url(#{clip})"},
            "".join(groups_markup),
        ),
        *frame.plot_chrome(
            layout,
            clip_id=clip,
            note="Scale follows the visible points",
            subtitle=subtitle,
            crosshair_line=False,
            clip_pad=12.0,
        ),
    ]
    total = sum(len(points[g]) for g in order)
    noun = "Bubble" if kind is ChartKind.BUBBLE else "Scatter"
    return Chart(
        kind=kind,
        title=title or "",
        description=(
            f"{noun} chart of {mk.clean(y, 40)} against {mk.clean(x, 40)}, "
            f"{total} points in {len(order)} "
            f"{'group' if len(order) == 1 else 'groups'}."
        ),
        width=width,
        height=height,
        body="".join(body),
        spec=spec,
        table=_table(title, x, y, size, order, points, (tip_x, tip_y, tip_s)),
    )


def _table(
    title: str | None,
    x: str,
    y: str,
    size: str | None,
    order: list[str],
    points: dict[str, list[tuple[float, float, float]]],
    decimals: tuple[int, int, int],
) -> str:
    names = ["Group", x, y] + ([size] if size is not None else [])
    head = "".join(
        mk.element("th", {"scope": "col"}, mk.text(name, MAX_NAME))
        for name in names
    )
    rows = []
    for group in order:
        for px_, py_, ps_ in points[group]:
            cells = [
                mk.element("th", {"scope": "row"}, mk.text(group, MAX_NAME)),
                mk.element("td", {}, mk.text(f"{px_:.{decimals[0]}f}")),
                mk.element("td", {}, mk.text(f"{py_:.{decimals[1]}f}")),
            ]
            if size is not None:
                cells.append(
                    mk.element("td", {}, mk.text(f"{ps_:.{decimals[2]}f}"))
                )
            rows.append(mk.element("tr", {}, "".join(cells)))
    return mk.element(
        "details",
        {"class_": "bc-table"},
        mk.element("summary", {}, "Table")
        + mk.element(
            "table",
            {},
            mk.element("caption", {}, mk.text(title or "Chart data"))
            + mk.element("thead", {}, mk.element("tr", {}, head))
            + mk.element("tbody", {}, "".join(rows)),
        ),
    )

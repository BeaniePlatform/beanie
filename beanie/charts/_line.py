"""Line and area charts."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable, Sequence
from typing import Any

from beanie._numbers import number_of
from beanie.charts import _data as data_
from beanie.charts import _dots
from beanie.charts import _frame as frame
from beanie.charts import _markup as mk
from beanie.charts import _parts as parts
from beanie.charts import _series as ser
from beanie.charts._chart import Chart, chart_id
from beanie.charts._kinds import (
    AxisFloor,
    AxisKind,
    ChartKind,
    SeriesRole,
    StackMode,
)
from beanie.charts._scale import (
    Axis,
    Scale,
    decimals_of,
    linear,
    nice_axis,
    value_decimals,
)
from beanie.charts._tokens import MAX_DOTS
from beanie.exceptions import ChartError

_NOTE = {ChartKind.LINE: "lines", ChartKind.AREA: "lines"}


def build(
    kind: ChartKind,
    data: Any,
    x: str,
    y: str | Sequence[str],
    *,
    color: str | None,
    accent: str | None,
    title: str | None,
    subtitle: str | None,
    reference: frame.ReferenceValue,
    highlight: tuple[Any, Any] | None,
    width: int,
    height: int,
    stack: bool | str | None = None,
    point_size: float | None = None,
) -> Chart:
    ser.check_size(width, height)
    point_size = _dots.check_point_size(point_size)
    columns = data_.to_columns(data)
    x_axis, named = ser.split_series(columns, x, y, color)
    names = [name for name, _ in named]
    series = ser.make_series(names, ser.aligned(x_axis, named), accent)
    count = len(x_axis.keys)
    references = frame.references(reference)

    flat = [v for s in series for v in s.values if v is not None]
    if not flat or count == 0:
        raise ChartError(
            "there are no numbers to draw",
            hint="Give at least one row with a number in the y column.",
        )
    mode = frame.stack_mode(stack)
    suffix = ""
    layers: list[tuple[list[float], list[float]]] = []
    if mode is StackMode.NONE:
        low = min([*flat, *references])
        high = max([*flat, *references])
        # an area is filled down to zero, so zero stays on its axis
        floor = (
            AxisFloor.ZERO
            if kind is ChartKind.AREA or low >= 0
            else AxisFloor.DATA
        )
        axis = nice_axis(low, high, floor)
        tooltip_decimals = value_decimals([s.values for s in series])
    else:
        if min(flat) < 0:
            raise ChartError(
                "stacked areas need numbers at or above zero",
                hint="Draw the areas without stack, or remove the negative numbers first.",
            )
        floor = AxisFloor.ZERO
        shown = ser.shares(series) if mode is StackMode.PERCENT else series
        layers = _layers(shown)
        if mode is StackMode.PERCENT:
            if any(not 0 <= ref <= 100 for ref in references):
                raise ChartError(
                    "a reference of a percent area is a share from 0 to 100, "
                    "and the axis is fixed",
                    hint="Give a reference from 0 to 100, or draw the area "
                    "with stack=True.",
                )
            axis = Axis(0.0, 100.0, 20.0, 0)
            suffix = "%"
            tooltip_decimals = 1
        else:
            tops = [layer[1][i] for layer in layers for i in range(count)]
            axis = nice_axis(
                min([0.0, *references]),
                max(tops + references),
                AxisFloor.ZERO,
            )
            tooltip_decimals = value_decimals([s.values for s in series])
    axis_decimals = decimals_of(axis.step)

    # -- the layout -------------------------------------------------------
    tick_text = [f"{t:.{axis_decimals}f}{suffix}" for t in axis.ticks]
    left = max(
        56.0, 16 + parts.estimate_width(max(tick_text, key=len), 12) + 8
    )
    for s in series:
        s.end = mode is StackMode.NONE and (
            s.role is SeriesRole.ACCENT
            or (len(series) <= 4 and s.role is SeriesRole.PLAIN)
        )
    end_values = [
        f"{last:.{tooltip_decimals}f}"
        for s in series
        if s.end and (last := _last(s.values)) is not None
    ]
    right = 24.0
    if end_values:
        right = max(
            24.0, parts.estimate_width(max(end_values, key=len), 14) + 20
        )
    head, legend_markup, top = frame.header_and_legend(
        series, title, subtitle, left, width
    )
    layout = frame.plot_layout(
        width, height, left, top, width - right, height - 44.0
    )

    # -- the positions ----------------------------------------------------
    y_of = linear(axis.minimum, axis.maximum, layout.y1, layout.y0)
    px = frame.x_positions(x_axis, layout)
    x_pos = _x_function(x_axis, px, layout)

    spec = {
        "v": 1,
        "type": kind,
        "w": width,
        "h": height,
        "plot": frame.plot_box(layout),
        "x": {
            "kind": x_axis.kind,
            "px": [round(p, 2) for p in px],
            "labels": x_axis.labels,
            "tips": x_axis.tips,
        },
        "y": {
            "min": axis.minimum,
            "max": axis.maximum,
            "floor": floor,
            "fmt": {"d": tooltip_decimals, "p": "", "s": suffix},
        },
        "stack": mode,
        "series": [
            {
                "name": mk.clean(s.name, 60),
                "role": s.role,
                "color": s.token,
                "values": [
                    None if v is None else round(v, 6) for v in s.values
                ],
                **({"end": True} if s.end else {}),
            }
            for s in series
        ],
        "refs": references,
    }
    figure_id = chart_id(spec)

    grid, yaxis = parts.value_axis(
        axis, y_of, layout, axis_decimals, "", suffix
    )
    xticks = _x_ticks(x_axis, px)

    # -- the marks --------------------------------------------------------
    clip = f"{figure_id}-c"
    marks = []
    for index, s in enumerate(series):
        if mode is StackMode.NONE:
            marks.append(
                _series_marks(
                    kind, index, s, px, y_of, layout, count, point_size
                )
            )
        else:
            marks.append(_layer_marks(index, s, px, y_of, layers[index]))
    plot = mk.element(
        "g",
        {"class_": "bc-plot", "clip-path": f"url(#{clip})"},
        "".join(marks),
    )
    refs = "".join(_reference(v, y_of, layout) for v in references)
    ends = _end_labels(series, px, y_of, tooltip_decimals)
    body = [
        frame.background(width, height),
        head,
        legend_markup,
        _highlight(highlight, x_pos, layout),
        grid,
        yaxis,
        parts.x_axis(xticks, layout),
        plot,
        refs,
        mk.element("g", {"class_": "bc-endlabels"}, ends),
        *frame.plot_chrome(
            layout,
            clip_id=clip,
            note=f"Scale follows the visible {_NOTE[kind]}",
            subtitle=subtitle,
        ),
    ]

    description = (
        f"{'Area' if kind is ChartKind.AREA else 'Line'} chart, {len(series)} "
        f"series, {count} points, from {x_axis.tips[0]} to {x_axis.tips[-1]}."
    )
    return Chart(
        kind=kind,
        title=title or "",
        description=description,
        width=width,
        height=height,
        body="".join(body),
        spec=spec,
        table=parts.table(
            title or "Chart data",
            x,
            x_axis.tips,
            ser.shares(series) if mode is StackMode.PERCENT else series,
            tooltip_decimals,
            "",
            suffix,
        ),
    )


def _layers(
    series: Sequence[parts.Series],
) -> list[tuple[list[float], list[float]]]:
    """The lower and the upper edge of every series in a stack (a gap is 0)."""
    running = [0.0] * len(series[0].values)
    layers = []
    for s in series:
        lower = list(running)
        for i, value in enumerate(s.values):
            running[i] += value or 0.0
        layers.append((lower, list(running)))
    return layers


def _layer_marks(
    index: int,
    s: parts.Series,
    px: Sequence[float],
    y_of: Scale,
    layer: tuple[list[float], list[float]],
) -> str:
    lower, upper = layer
    top = [(px[i], y_of(v)) for i, v in enumerate(upper)]
    bottom = [(px[i], y_of(v)) for i, v in enumerate(lower)]
    d = "".join(
        f"{'L' if i else 'M'}{mk.number(x_)} {mk.number(y_)}"
        for i, (x_, y_) in enumerate(top)
    ) + "".join(
        f"L{mk.number(x_)} {mk.number(y_)}" for x_, y_ in reversed(bottom)
    )
    fill = parts.color(s.token)
    path = mk.element(
        "path",
        {
            "class_": "bc-line",
            "data-s": index,
            "d": d + "Z",
            "fill": fill,
            "fill-opacity": 0.85,
            "stroke": parts.color("surface"),
            "stroke-width": 1.5,
            "stroke-linejoin": "round",
        },
    )
    return mk.element("g", {"class_": "bc-s", "data-s": index}, path)


def _last(values: Sequence[float | None]) -> float | None:
    for value in reversed(values):
        if value is not None:
            return value
    return None


def _x_function(
    x_axis: ser.XAxisData, px: Sequence[float], layout: parts.Layout
) -> Callable[[Any], float]:
    if x_axis.kind is AxisKind.CATEGORY:
        positions = dict(zip(x_axis.keys, px, strict=True))

        def lookup(value: Any) -> float:
            key = mk.plain(value)
            if key not in positions:
                raise ChartError(
                    f"highlight: {key!r} is not an x value",
                    hint="Pass values that are in the x column.",
                )
            return positions[key]

        return lookup
    keys = [float(k) for k in x_axis.keys]
    scale = linear(keys[0], keys[-1], layout.x0, layout.x1)

    def convert(value: Any) -> float:
        if x_axis.kind is AxisKind.TIME:
            if not isinstance(value, dt.date):
                raise ChartError(
                    "highlight on a time axis takes dates",
                    hint="Pass dates, for example highlight=(date(2026, 1, 1), date(2026, 3, 1)).",
                )
            return scale(data_.timestamp(value))
        converted = number_of(value)
        if converted is None:
            raise ChartError(
                "highlight on a number axis takes finite numbers",
                hint="Pass finite numbers, for example highlight=(10, 20).",
            )
        return scale(converted)

    return convert


def _x_ticks(
    x_axis: ser.XAxisData, px: Sequence[float]
) -> list[tuple[float, str]]:
    count = len(px)
    step = max(1, math.ceil(count / 7))
    result: list[tuple[float, str]] = []
    last = -1e9
    for index in range(0, count, step):
        if px[index] - last >= 64:
            result.append((px[index], x_axis.labels[index]))
            last = px[index]
    return result


def _highlight(
    highlight: tuple[Any, Any] | None,
    x_pos: Callable[[Any], float],
    layout: parts.Layout,
) -> str:
    if highlight is None:
        return ""
    if not isinstance(highlight, (tuple, list)) or len(highlight) != 2:
        raise ChartError(
            "highlight is a pair: the start and the end of the x range",
            hint="Pass highlight=(start, end), two values of the x axis such as two dates.",
        )
    start, stop = sorted((x_pos(highlight[0]), x_pos(highlight[1])))
    return mk.element(
        "rect",
        {
            "class_": "bc-hl",
            "x": start,
            "y": layout.y0,
            "width": max(stop - start, 1.0),
            "height": layout.y1 - layout.y0,
            "fill": parts.color("ink"),
            "fill-opacity": 0.06,
        },
    )


def _reference(value: float, y_of: Scale, layout: parts.Layout) -> str:
    y = y_of(value)
    return mk.element(
        "path",
        {
            "class_": "bc-ref",
            "data-v": mk.number(value),
            "d": f"M{mk.number(layout.x0)} {mk.number(y)}H{mk.number(layout.x1)}",
            "stroke": parts.color("ink2"),
            "stroke-width": 1,
            "stroke-dasharray": "4 4",
            "fill": "none",
        },
    ) + parts.label(
        layout.x1,
        y - 6,
        mk.number(value),
        anchor="end",
        fill="ink2",
        class_="bc-reflab",
        extra={"data-v": mk.number(value)},
    )


def _series_marks(
    kind: ChartKind,
    index: int,
    s: parts.Series,
    px: Sequence[float],
    y_of: Scale,
    layout: parts.Layout,
    count: int,
    point_size: float | None = None,
) -> str:
    points = [
        None if v is None else (px[i], y_of(v)) for i, v in enumerate(s.values)
    ]
    base = min(max(y_of(0.0), layout.y0), layout.y1)
    d = frame.line_path(points, base if kind is ChartKind.AREA else None)
    stroke = parts.color(s.token)
    width = 1.2 if s.role is SeriesRole.CONTEXT else 2.4
    line = mk.element(
        "path",
        {
            "class_": "bc-line",
            "data-s": index,
            "d": d,
            "fill": stroke if kind is ChartKind.AREA else "none",
            "fill-opacity": 0.18 if kind is ChartKind.AREA else None,
            "stroke": stroke,
            "stroke-width": width,
            "stroke-linecap": "round",
            "stroke-linejoin": "round",
        },
    )
    dots = ""
    if count <= MAX_DOTS:
        radius = point_size or _dots.line_radius(count, layout.x1 - layout.x0)
        dots = "".join(
            mk.element(
                "circle",
                {
                    "class_": "bc-dot",
                    "data-s": index,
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
    return mk.element("g", {"class_": "bc-s", "data-s": index}, line + dots)


def _end_labels(
    series: Sequence[parts.Series],
    px: Sequence[float],
    y_of: Scale,
    decimals: int,
) -> str:
    placed: list[float] = []
    out: list[str] = []
    candidates: list[tuple[float, int, int, float]] = []
    for index, s in enumerate(series):
        if not s.end:
            continue
        last_index: int | None = None
        last_value: float | None = None
        for i in range(len(s.values) - 1, -1, -1):
            value = s.values[i]
            if value is not None:
                last_index = i
                last_value = value
                break
        if last_index is None or last_value is None:
            continue
        candidates.append((y_of(last_value), index, last_index, last_value))
    for y, index, last_index, last_value in sorted(candidates):
        if any(abs(y - other) < 14 for other in placed):
            continue
        placed.append(y)
        out.append(
            parts.label(
                px[last_index] + 8,
                y + 5,
                f"{last_value:.{decimals}f}",
                size=14,
                weight=700,
                fill="ink",
                class_="bc-end",
                extra={"data-s": index},
            )
        )
    return "".join(out)

"""Bar charts (vertical, horizontal, grouped, stacked) and histograms."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from beanie.charts import _data as data_
from beanie.charts import _frame as frame
from beanie.charts import _markup as mk
from beanie.charts import _parts as parts
from beanie.charts import _series as ser
from beanie.charts._chart import Chart, chart_id
from beanie.charts._kinds import AxisFloor, AxisKind, ChartKind, StackMode
from beanie.charts._scale import (
    Axis,
    Scale,
    decimals_of,
    linear,
    nice_axis,
    value_decimals,
)
from beanie.charts._tokens import MAX_CATEGORIES
from beanie.exceptions import ChartError

_NOTE = "Scale follows the visible bars"
_LABEL_CHARS = 22


@dataclass(frozen=True)
class _BarGeometry:
    """Immutable geometry and formatting parameters for bar mark rendering."""

    kind: ChartKind
    centers: Sequence[float]
    value_of: Scale
    group: float
    thickness: float
    gap: float
    mode: StackMode
    horizontal: bool
    tips: Sequence[str]
    decimals: int


def build(
    kind: ChartKind,
    data: Any,
    x: str,
    y: str | Sequence[str],
    *,
    color: str | None,
    accent: str | None,
    stack: bool | str | None,
    title: str | None,
    subtitle: str | None,
    reference: frame.ReferenceValue,
    width: int,
    height: int,
    horizontal: bool = False,
    edge_labels: Sequence[str] | None = None,
    tips: Sequence[str] | None = None,
) -> Chart:
    ser.check_size(width, height)
    mode = frame.stack_mode(stack)
    columns = data_.to_columns(data)
    x_axis, named = ser.split_series(columns, x, y, color)
    names = [name for name, _ in named]
    series = ser.make_series(names, ser.aligned(x_axis, named), accent)
    count = len(x_axis.keys)
    if count > MAX_CATEGORIES:
        raise ChartError(
            f"a chart shows at most {MAX_CATEGORIES} bars per series, the "
            f"data has {count}; group or cut it in the query first",
            hint="Group or cut the data in the query, then draw the result.",
        )
    references = frame.references(reference)
    flat = [v for s in series for v in s.values if v is not None]
    if not flat:
        raise ChartError(
            "there are no numbers to draw",
            hint="Give at least one row with a number in the y column.",
        )
    if mode is not StackMode.NONE and any(v < 0 for v in flat):
        raise ChartError(
            "stacked bars need numbers at or above zero",
            hint="Draw the bars without stack, or remove the negative numbers first.",
        )

    totals = [sum(s.values[i] or 0.0 for s in series) for i in range(count)]
    if mode is StackMode.PERCENT:
        axis = Axis(0.0, 100.0, 20.0, 0)
        suffix = "%"
    else:
        suffix = ""
        top = max(totals) if mode is StackMode.STACK else max(flat)
        bottom = 0.0 if mode is StackMode.STACK else min(flat)
        axis = nice_axis(
            min(bottom, *references) if references else bottom,
            max(top, *references) if references else top,
            AxisFloor.ZERO,
        )
    table_series = ser.shares(series) if mode is StackMode.PERCENT else series
    tooltip_decimals = (
        1
        if mode is StackMode.PERCENT
        else value_decimals([s.values for s in series])
    )
    axis_decimals = decimals_of(axis.step)

    # -- layout -----------------------------------------------------------
    tick_text = [f"{t:.{axis_decimals}f}{suffix}" for t in axis.ticks]
    category_labels = [
        mk.clean(label, _LABEL_CHARS) for label in x_axis.labels
    ]
    if horizontal:
        left = min(
            220.0,
            max(
                56.0,
                16
                + parts.estimate_width(max(category_labels, key=len), 12)
                + 8,
            ),
        )
    else:
        left = max(
            56.0, 16 + parts.estimate_width(max(tick_text, key=len), 12) + 8
        )
    head, legend_markup, top_edge = frame.header_and_legend(
        series, title, subtitle, left, width
    )
    layout = frame.plot_layout(
        width, height, left, top_edge, width - 24.0, height - 44.0
    )

    # -- positions --------------------------------------------------------
    along = (layout.y1 - layout.y0) if horizontal else (layout.x1 - layout.x0)
    band = along / count
    group = min(band * (0.9 if kind is ChartKind.HISTOGRAM else 0.72), 160.0)
    per_group = 1 if mode is not StackMode.NONE else len(series)
    gap = 2.0 if per_group > 1 else 0.0
    thickness = (group - (per_group - 1) * gap) / per_group
    if horizontal:
        value_of = linear(axis.minimum, axis.maximum, layout.x0, layout.x1)
        origin = layout.y0
    else:
        value_of = linear(axis.minimum, axis.maximum, layout.y1, layout.y0)
        origin = layout.x0
    centers = [origin + band * (i + 0.5) for i in range(count)]
    zero_at = value_of(max(axis.minimum, min(0.0, axis.maximum)))
    scale_max = axis.maximum
    resolved_tips = list(tips) if tips is not None else x_axis.tips

    spec = {
        "v": 1,
        "type": kind,
        "w": width,
        "h": height,
        "plot": frame.plot_box(layout),
        "x": {
            "kind": AxisKind.CATEGORY,
            "px": [round(c, 2) for c in centers],
            "labels": x_axis.labels,
            "tips": resolved_tips,
        },
        "y": {
            "min": axis.minimum,
            "max": scale_max,
            "floor": AxisFloor.ZERO,
            "fmt": {"d": tooltip_decimals, "p": "", "s": suffix},
        },
        "stack": mode,
        "bars": {
            "w": round(thickness, 2),
            "gap": gap,
            "mode": "group" if mode is StackMode.NONE else mode.value,
            "base": round(zero_at, 2),
            "group": round(group, 2),
            "horizontal": horizontal,
        },
        "series": [
            {
                "name": mk.clean(s.name, 60),
                "role": s.role,
                "color": s.token,
                "values": [
                    None if v is None else round(v, 6) for v in s.values
                ],
            }
            for s in series
        ],
        "refs": references,
    }
    figure_id = chart_id(spec)
    clip = f"{figure_id}-c"

    grid, yaxis = _value_axis(
        axis, value_of, layout, axis_decimals, suffix, horizontal
    )
    ticks = _category_ticks(
        centers,
        x_axis.labels,
        band,
        horizontal,
        edge_labels,
        origin,
        count,
    )
    geometry = _BarGeometry(
        kind=kind,
        centers=centers,
        value_of=value_of,
        group=group,
        thickness=thickness,
        gap=gap,
        mode=mode,
        horizontal=horizontal,
        tips=resolved_tips,
        decimals=tooltip_decimals,
    )
    plot = mk.element(
        "g",
        {"class_": "bc-plot", "clip-path": f"url(#{clip})"},
        _render_bars(series, geometry, totals),
    )
    refs = "".join(
        _reference(v, value_of, layout, horizontal) for v in references
    )
    body = [
        frame.background(width, height),
        head,
        legend_markup,
        grid,
        yaxis,
        _category_axis(ticks, layout, horizontal),
        plot,
        refs,
        *frame.plot_chrome(
            layout, clip_id=clip, note=_NOTE, subtitle=subtitle
        ),
    ]
    noun = {
        ChartKind.BAR: "Bar",
        ChartKind.BARH: "Bar",
        ChartKind.HISTOGRAM: "Histogram",
    }[kind]
    description = (
        f"{noun} chart, {len(series)} series, {count} "
        f"{'bins' if kind is ChartKind.HISTOGRAM else 'bars'}, "
        f"from {resolved_tips[0]} to {resolved_tips[-1]}."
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
            resolved_tips,
            table_series,
            tooltip_decimals,
            "",
            suffix,
        ),
    )


def _value_axis(
    axis: Axis,
    value_of: Scale,
    layout: parts.Layout,
    decimals: int,
    suffix: str,
    horizontal: bool,
) -> tuple[str, str]:
    if not horizontal:
        return parts.value_axis(axis, value_of, layout, decimals, "", suffix)
    lines = []
    labels = []
    for tick in axis.ticks:
        x = value_of(tick)
        lines.append(
            mk.element(
                "path",
                {
                    "class_": "bc-gl",
                    "d": f"M{mk.number(x)} {mk.number(layout.y0)}V{mk.number(layout.y1)}",
                    "stroke": parts.color("grid"),
                    "stroke-width": 0.8,
                    "fill": "none",
                },
            )
        )
        labels.append(
            parts.label(
                x,
                layout.y1 + 22,
                f"{tick:.{decimals}f}{suffix}",
                anchor="middle",
                class_="bc-yt",
            )
        )
    return (
        mk.element("g", {"class_": "bc-grid"}, "".join(lines)),
        mk.element("g", {"class_": "bc-yaxis"}, "".join(labels)),
    )


def _category_ticks(
    centers: Sequence[float],
    labels: Sequence[str],
    band: float,
    horizontal: bool,
    edge_labels: Sequence[str] | None,
    origin: float,
    count: int,
) -> list[tuple[float, str]]:
    if edge_labels is not None:
        step = max(1, math.ceil(len(edge_labels) / 8))
        return [
            (origin + band * i, edge_labels[i])
            for i in range(0, len(edge_labels), step)
        ]
    if horizontal:
        return list(zip(centers, labels, strict=True))
    each = max(1, math.ceil(64 / band)) if band > 0 else 1
    return [(centers[i], labels[i]) for i in range(0, count, each)]


def _category_axis(
    ticks: Sequence[tuple[float, str]], layout: parts.Layout, horizontal: bool
) -> str:
    if not horizontal:
        return parts.x_axis(ticks, layout)
    base = mk.element(
        "path",
        {
            "class_": "bc-axisline",
            "d": f"M{mk.number(layout.x0)} {mk.number(layout.y0)}V{mk.number(layout.y1)}",
            "stroke": parts.color("axis"),
            "stroke-width": 1,
            "fill": "none",
        },
    )
    texts = "".join(
        parts.label(
            layout.x0 - 8,
            position + 4,
            content,
            anchor="end",
            limit=_LABEL_CHARS,
            class_="bc-xt",
        )
        for position, content in ticks
    )
    return base + mk.element("g", {"class_": "bc-xaxis"}, texts)


def _render_bars(
    series: Sequence[parts.Series],
    geom: _BarGeometry,
    totals: Sequence[float],
) -> str:
    running = [0.0] * len(geom.centers)
    groups: list[str] = []
    for index, s in enumerate(series):
        rects: list[str] = []
        for i, value in enumerate(s.values):
            if value is None:
                continue
            if geom.mode is StackMode.STACK:
                start, end = running[i], running[i] + value
                running[i] = end
            elif geom.mode is StackMode.PERCENT:
                share = 0.0 if totals[i] == 0 else 100.0 * value / totals[i]
                start, end = running[i], running[i] + share
                running[i] = end
            else:
                start, end = 0.0, value
            first, second = geom.value_of(start), geom.value_of(end)
            low_edge, high_edge = sorted((first, second))
            size = max(high_edge - low_edge, 0.0)
            if geom.mode is StackMode.NONE:
                offset = -geom.group / 2 + index * (geom.thickness + geom.gap)
            else:
                offset = -geom.thickness / 2
            along = geom.centers[i] + offset
            stacked = geom.mode is not StackMode.NONE
            attrs: dict[str, object] = {
                "class_": "bc-bar",
                "data-s": index,
                "data-i": i,
                "rx": 3,
                "fill": parts.color(s.token),
                "stroke": parts.color("surface") if stacked else None,
                "stroke-width": 1.5 if stacked else None,
            }
            if geom.horizontal:
                attrs.update(
                    {
                        "x": low_edge,
                        "y": along,
                        "width": size,
                        "height": geom.thickness,
                    }
                )
            else:
                attrs.update(
                    {
                        "x": along,
                        "y": low_edge,
                        "width": geom.thickness,
                        "height": size,
                    }
                )
            if geom.kind is ChartKind.HISTOGRAM:
                attrs["data-tip"] = (
                    f"{geom.tips[i]}: {value:.{geom.decimals}f}"
                )
            rects.append(mk.element("rect", attrs))
        groups.append(
            mk.element(
                "g", {"class_": "bc-s", "data-s": index}, "".join(rects)
            )
        )
    return "".join(groups)


def _reference(
    value: float, value_of: Scale, layout: parts.Layout, horizontal: bool
) -> str:
    position = value_of(value)
    d = (
        f"M{mk.number(position)} {mk.number(layout.y0)}V{mk.number(layout.y1)}"
        if horizontal
        else f"M{mk.number(layout.x0)} {mk.number(position)}H{mk.number(layout.x1)}"
    )
    return mk.element(
        "path",
        {
            "class_": "bc-ref",
            "data-v": mk.number(value),
            "d": d,
            "stroke": parts.color("ink2"),
            "stroke-width": 1,
            "stroke-dasharray": "4 4",
            "fill": "none",
        },
    )


def histogram_bins(
    values: Sequence[float | None], bins: int
) -> tuple[list[float], list[int]]:
    """Equal-width bins from the smallest to the largest value."""
    numbers = [v for v in values if v is not None]
    if not numbers:
        raise ChartError(
            "there are no numbers to draw",
            hint="Give at least one row with a number in the x column.",
        )
    if (
        isinstance(bins, bool)
        or not isinstance(bins, int)
        or not 1 <= bins <= MAX_CATEGORIES
    ):
        raise ChartError(
            f"bins is a whole number from 1 to {MAX_CATEGORIES}",
            hint="Pass bins as a whole number of bars, for example ten.",
        )
    low, high = min(numbers), max(numbers)
    if high == low:
        high = low + 1.0
    span = high - low
    if not math.isfinite(span):
        raise ChartError(
            "the range of values is too large to compute finite histogram bins",
            hint="Scale or filter the values so their range is finite.",
        )
    width = span / bins
    edges = [low + width * i for i in range(bins + 1)]
    counts = [0] * bins
    for value in numbers:
        index = min(int((value - low) / width), bins - 1)
        counts[index] += 1
    return edges, counts


def edge_text(edges: Sequence[float]) -> list[str]:
    """The edges as short text with just the decimals the width needs."""
    if all(math.isclose(e, round(e), abs_tol=1e-9) for e in edges):
        return [str(round(e)) for e in edges]
    width = edges[1] - edges[0]
    decimals = min(6, max(0, 1 - math.floor(math.log10(width))))
    return [f"{edge:.{decimals}f}" for edge in edges]

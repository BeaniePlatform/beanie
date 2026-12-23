"""
Charts from a Frame result, drawn as SVG with no dependency.

    from beanie import charts

    chart = charts.line(rows, x="day", y="revenue")
    chart.svg()         # a static picture (a str, no script)
    chart.html()        # a figure for a page that loads beanie-charts.js
    chart.save("revenue.svg")

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from beanie._moved import old_names
from beanie.charts import (
    _bars,
    _data,
    _funnel,
    _heatmap,
    _line,
    _multiples,
    _scatter,
)
from beanie.charts._chart import Chart
from beanie.charts._kinds import ChartKind
from beanie.exceptions import ChartError as _ChartError

__all__ = [
    "Chart",
    "ChartKind",
    "area",
    "bar",
    "barh",
    "funnel",
    "heatmap",
    "hist",
    "histogram",
    "line",
    "multiples",
    "scatter",
]


def bar(
    data: Any,
    x: str,
    y: str | Sequence[str],
    *,
    color: str | None = None,
    accent: str | None = None,
    stack: bool | str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    reference: float | Sequence[float] | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """
    A vertical bar chart. Several series are grouped; `stack=True` stacks
    them and `stack="percent"` stacks them to 100 percent.
    """
    return _bars.build(
        ChartKind.BAR,
        data,
        x,
        y,
        color=color,
        accent=accent,
        stack=stack,
        title=title,
        subtitle=subtitle,
        reference=reference,
        width=width,
        height=height,
    )


def barh(
    data: Any,
    x: str,
    y: str | Sequence[str],
    *,
    color: str | None = None,
    accent: str | None = None,
    stack: bool | str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    reference: float | Sequence[float] | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """A horizontal bar chart: like `bar`, categories down the left side."""
    return _bars.build(
        ChartKind.BARH,
        data,
        x,
        y,
        color=color,
        accent=accent,
        stack=stack,
        title=title,
        subtitle=subtitle,
        reference=reference,
        width=width,
        height=height,
        horizontal=True,
    )


def histogram(
    data: Any,
    x: str,
    *,
    bins: int = 20,
    accent: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    reference: float | Sequence[float] | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """A histogram of the numbers in column `x`, in `bins` equal bins."""
    columns = _data.to_columns(data)
    values = _data.numbers(_data.column(columns, x), x)
    edges, counts = _bars.histogram_bins(values, bins)
    edge_labels = _bars.edge_text(edges)
    if len(set(edge_labels)) != len(edge_labels):
        raise _ChartError(
            f"the values are too close together for {bins} bins; use fewer "
            "bins or scale the data first",
            hint="Pass a smaller bins, or scale the data first.",
        )
    labels = [
        f"{edge_labels[i]} to {edge_labels[i + 1]}" for i in range(len(counts))
    ]
    return _bars.build(
        ChartKind.HISTOGRAM,
        {"bin": labels, "Count": counts},
        "bin",
        "Count",
        color=None,
        accent=accent,
        stack=None,
        title=title,
        subtitle=subtitle,
        reference=reference,
        width=width,
        height=height,
        edge_labels=edge_labels,
        tips=labels,
    )


hist = histogram


def line(
    data: Any,
    x: str,
    y: str | Sequence[str],
    *,
    color: str | None = None,
    accent: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    reference: float | Sequence[float] | None = None,
    highlight: tuple[Any, Any] | None = None,
    point_size: float | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """
    A line chart. `data` is a list of dicts (a result of `to_list()`), a dict
    of lists, or a pandas, Polars or Arrow table. `y` is a column name or a
    list of names (one line each); with `color`, `y` is one name and the
    column `color` makes one line per value. `accent` names the one line
    that is drawn in the accent color over gray lines.

    Up to 120 points a line also shows its points under the pointer. Their
    radius is chosen for you (larger when the points are far apart);
    `point_size` sets it by hand (from above 0 to 20, in units of the picture).
    """
    return _line.build(
        ChartKind.LINE,
        data,
        x,
        y,
        color=color,
        accent=accent,
        title=title,
        subtitle=subtitle,
        reference=reference,
        highlight=highlight,
        point_size=point_size,
        width=width,
        height=height,
    )


def area(
    data: Any,
    x: str,
    y: str | Sequence[str],
    *,
    color: str | None = None,
    accent: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    reference: float | Sequence[float] | None = None,
    highlight: tuple[Any, Any] | None = None,
    stack: bool | str | None = None,
    point_size: float | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """
    An area chart: like `line`, filled down to zero. `stack=True` stacks the
    series, `stack="percent"` stacks them to 100 percent. `point_size` is the
    radius of the points of an unstacked area, as for `line`.
    """
    return _line.build(
        ChartKind.AREA,
        data,
        x,
        y,
        color=color,
        accent=accent,
        title=title,
        subtitle=subtitle,
        reference=reference,
        highlight=highlight,
        point_size=point_size,
        width=width,
        height=height,
        stack=stack,
    )


def scatter(
    data: Any,
    x: str,
    y: str,
    *,
    color: str | None = None,
    size: str | None = None,
    point_size: float | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """
    A scatter chart of two number columns. `color` makes one group per value
    (at most three). With `size` it is a bubble chart: the area of a bubble
    follows the number in that column.

    The radius of a point is chosen for you: large when the points have room,
    smaller when many of them crowd the plot. `point_size` sets it by hand
    (a radius from above 0 to 20, in units of the picture); a bubble chart
    does not take it, because there the size column is the radius.
    """
    return _scatter.build(
        data,
        x,
        y,
        color=color,
        size=size,
        point_size=point_size,
        title=title,
        subtitle=subtitle,
        width=width,
        height=height,
    )


def heatmap(
    data: Any,
    x: str,
    y: str,
    value: str,
    *,
    title: str | None = None,
    subtitle: str | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """
    A heatmap: one cell for every pair of `x` and `y`, colored by the number
    in `value`. Columns and rows keep the order of the data; a missing cell
    stays empty.
    """
    return _heatmap.build(
        data,
        x,
        y,
        value,
        title=title,
        subtitle=subtitle,
        width=width,
        height=height,
    )


def funnel(
    data: Any,
    x: str,
    y: str,
    *,
    accent: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """
    A funnel: one horizontal bar per step, in the order of the data. `x` is
    the column with the step names, `y` the column with the numbers. The
    bars use one blue ramp; `accent` names the one step that is drawn in the
    accent color over gray bars.
    """
    return _funnel.build(
        data,
        x,
        y,
        accent=accent,
        title=title,
        subtitle=subtitle,
        width=width,
        height=height,
    )


def multiples(
    data: Any,
    x: str,
    y: str | Sequence[str],
    by: str,
    *,
    kind: ChartKind = ChartKind.LINE,
    color: str | None = None,
    accent: str | None = None,
    point_size: float | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    width: int = 1000,
    height: int = 540,
) -> Chart:
    """
    Small multiples: one small chart for every value of the column `by`, all
    on the same scale. `kind` is `ChartKind.LINE`, `ChartKind.AREA` or `ChartKind.BAR`. `y` and `color`
    work as in `line` (the same series in every panel); at most 36 panels.
    `point_size` is the radius of the points of a line or area panel, as for
    `line`.
    """
    return _multiples.build(
        data,
        x,
        y,
        by,
        kind=kind,
        color=color,
        accent=accent,
        point_size=point_size,
        title=title,
        subtitle=subtitle,
        width=width,
        height=height,
    )


__getattr__ = old_names(__name__)

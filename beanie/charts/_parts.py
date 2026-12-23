"""The shared parts of a chart: colors, text, title, legend, axes, table.

All text that comes from the data goes through `_markup`; the numbers that
come from our own geometry go through `_markup.number` or `attrs`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from beanie.charts import _markup as mk
from beanie.charts._kinds import SeriesRole
from beanie.charts._scale import Axis, Scale
from beanie.charts._tokens import FONT, MAX_NAME, THEMES

LIGHT: Mapping[str, str] = THEMES["light"]


def color(token: str) -> str:
    """A color as a css variable with the light value as the fallback."""
    return f"var(--bc-{token},{LIGHT[token]})"


def estimate_width(value: str, size: float) -> float:
    """The width of a text in pixels, estimated (no font is available)."""
    return len(value) * size * 0.56


def label(
    x: float,
    y: float,
    content: object,
    *,
    size: float = 12,
    weight: int = 400,
    fill: str = "muted",
    anchor: str | None = None,
    limit: int = 120,
    class_: str | None = None,
    hidden: bool = False,
    extra: Mapping[str, object] | None = None,
) -> str:
    """A text element with every look attribute written on it."""
    return mk.element(
        "text",
        {
            "class_": class_,
            "x": x,
            "y": y,
            "font-size": size,
            "font-weight": weight,
            "fill": color(fill),
            "text-anchor": anchor,
            "hidden": hidden,
            **(extra or {}),
        },
        mk.text(content, limit),
    )


@dataclass
class Series:
    """A series of a chart: a name, a color token and one value per x."""

    name: str
    token: str
    role: SeriesRole
    values: list[float | None]
    end: bool = False
    extra: dict[str, object] = field(default_factory=dict)


@dataclass
class Layout:
    """The sizes of a chart in viewBox units."""

    width: int
    height: int
    x0: float
    y0: float
    x1: float
    y1: float


def header(
    title: str | None, subtitle: str | None, left: float
) -> tuple[str, float]:
    """The title and the subtitle, and the y where the next part starts."""
    parts = []
    cursor = 16.0
    if title:
        parts.append(
            label(
                left,
                34,
                title,
                size=22,
                weight=700,
                fill="ink",
                class_="bc-title",
            )
        )
        cursor = 50.0
    if subtitle:
        parts.append(
            label(
                left,
                58,
                subtitle,
                size=14,
                fill="ink2",
                class_="bc-subtitle",
            )
        )
        cursor = 70.0
    return "".join(parts), cursor


def legend(
    series: Sequence[Series], left: float, right: float, top: float
) -> tuple[str, float]:
    """
    The legend: one entry per series (a short stroke of the color and the
    name, always in ink), wrapped into rows. Returns the markup and its
    height.
    """
    rows = 0
    x = left
    parts = []
    for index, item in enumerate(series):
        name = mk.clean(item.name, MAX_NAME)
        entry_width = 24 + estimate_width(name, 13) + 22
        if x > left and x + entry_width > right:
            rows += 1
            x = left
        y = top + rows * 26
        parts.append(
            mk.element(
                "g",
                {
                    "class_": "bc-lg",
                    "data-s": index,
                    "role": "button",
                    "tabindex": 0,
                    "aria-pressed": "true",
                    "aria-label": f"{name}, show or hide",
                },
                mk.element(
                    "rect",
                    {
                        "class_": "bc-lg-hit",
                        "x": x - 6,
                        "y": y - 12,
                        "width": entry_width,
                        "height": 26,
                        "fill": "transparent",
                    },
                )
                + mk.element(
                    "path",
                    {
                        "class_": "bc-lg-key",
                        "d": f"M{mk.number(x)} {mk.number(y)}H{mk.number(x + 18)}",
                        "stroke": color(item.token),
                        "stroke-width": 3,
                        "stroke-linecap": "round",
                        "fill": "none",
                    },
                )
                + label(
                    x + 24,
                    y + 4,
                    name,
                    size=13,
                    fill="ink2",
                    limit=MAX_NAME,
                    class_="bc-lg-name",
                ),
            )
        )
        x += entry_width
    return mk.element("g", {"class_": "bc-legend"}, "".join(parts)), (
        (rows + 1) * 26 if series else 0
    )


def value_axis(
    axis: Axis,
    y_of: Scale,
    layout: Layout,
    decimals: int,
    prefix: str,
    suffix: str,
    *,
    extra: Mapping[str, object] | None = None,
) -> tuple[str, str]:
    """
    The grid lines and the value labels of a vertical value axis. `extra`
    are more attributes of the two groups (a small multiple marks its panel
    with `data-p`).
    """
    lines = []
    labels = []
    for tick in axis.ticks:
        y = y_of(tick)
        lines.append(
            mk.element(
                "path",
                {
                    "class_": "bc-gl",
                    "d": f"M{mk.number(layout.x0)} {mk.number(y)}H{mk.number(layout.x1)}",
                    "stroke": color("grid"),
                    "stroke-width": 0.8,
                    "fill": "none",
                },
            )
        )
        labels.append(
            label(
                layout.x0 - 8,
                y + 4,
                f"{prefix}{tick:.{decimals}f}{suffix}",
                anchor="end",
                class_="bc-yt",
            )
        )
    return (
        mk.element(
            "g", {"class_": "bc-grid", **(extra or {})}, "".join(lines)
        ),
        mk.element(
            "g", {"class_": "bc-yaxis", **(extra or {})}, "".join(labels)
        ),
    )


def x_axis(ticks: Sequence[tuple[float, str]], layout: Layout) -> str:
    """The base line and the labels under the plot."""
    base = mk.element(
        "path",
        {
            "class_": "bc-axisline",
            "d": f"M{mk.number(layout.x0)} {mk.number(layout.y1)}H{mk.number(layout.x1)}",
            "stroke": color("axis"),
            "stroke-width": 1,
            "fill": "none",
        },
    )
    texts = "".join(
        label(
            px,
            layout.y1 + 22,
            content,
            anchor="middle",
            limit=14,
            class_="bc-xt",
        )
        for px, content in ticks
    )
    return base + mk.element("g", {"class_": "bc-xaxis"}, texts)


def table(
    caption: str,
    x_name: str,
    x_labels: Sequence[str],
    series: Sequence[Series],
    decimals: int,
    prefix: str,
    suffix: str,
) -> str:
    """
    The table view: the same numbers as real table cells. With more than
    six series the table is long (a row for each series and x) instead of
    wide, so it stays readable on a phone.
    """
    if len(series) > MAX_TABLE_COLUMNS:
        return _long_table(
            caption, x_name, x_labels, series, decimals, prefix, suffix
        )
    head = "".join(
        mk.element("th", {"scope": "col"}, mk.text(name, MAX_NAME))
        for name in [x_name, *[s.name for s in series]]
    )
    rows = []
    for index, x_label in enumerate(x_labels):
        cells = [mk.element("th", {"scope": "row"}, mk.text(x_label))]
        for item in series:
            value = item.values[index]
            cells.append(
                mk.element(
                    "td",
                    {},
                    ""
                    if value is None
                    else mk.text(f"{prefix}{value:.{decimals}f}{suffix}"),
                )
            )
        rows.append(mk.element("tr", {}, "".join(cells)))
    return mk.element(
        "details",
        {"class_": "bc-table"},
        mk.element("summary", {}, "Table")
        + mk.element(
            "table",
            {},
            mk.element("caption", {}, mk.text(caption))
            + mk.element("thead", {}, mk.element("tr", {}, head))
            + mk.element("tbody", {}, "".join(rows)),
        ),
    )


MAX_TABLE_COLUMNS = 6


def _long_table(
    caption: str,
    x_name: str,
    x_labels: Sequence[str],
    series: Sequence[Series],
    decimals: int,
    prefix: str,
    suffix: str,
) -> str:
    head = "".join(
        mk.element("th", {"scope": "col"}, mk.text(name, MAX_NAME))
        for name in ["Series", x_name, "Value"]
    )
    rows = []
    for item in series:
        for index, x_label in enumerate(x_labels):
            value = item.values[index]
            if value is None:
                continue
            rows.append(
                mk.element(
                    "tr",
                    {},
                    mk.element(
                        "th", {"scope": "row"}, mk.text(item.name, MAX_NAME)
                    )
                    + mk.element("td", {}, mk.text(x_label))
                    + mk.element(
                        "td",
                        {},
                        mk.text(f"{prefix}{value:.{decimals}f}{suffix}"),
                    ),
                )
            )
    return mk.element(
        "details",
        {"class_": "bc-table"},
        mk.element("summary", {}, "Table")
        + mk.element(
            "table",
            {},
            mk.element("caption", {}, mk.text(caption))
            + mk.element("thead", {}, mk.element("tr", {}, head))
            + mk.element("tbody", {}, "".join(rows)),
        ),
    )


ROOT_FONT = {"font-family": FONT}

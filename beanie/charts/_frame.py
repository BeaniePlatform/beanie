"""Shared frame, chrome, validation and path helpers for chart builders."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from bson.decimal128 import Decimal128

from beanie._numbers import number_of
from beanie.charts import _markup as mk
from beanie.charts import _parts as parts
from beanie.charts import _series as ser
from beanie.charts._kinds import AxisKind, StackMode
from beanie.charts._scale import linear
from beanie.exceptions import ChartError

ReferenceNumber = float | Decimal | Decimal128
ReferenceValue = ReferenceNumber | Sequence[ReferenceNumber] | None
_NUMBER_TYPES = (int, float, Decimal, Decimal128)


def stack_mode(stack: bool | str | None) -> StackMode:
    """Parse a public `stack=` option into its internal `StackMode`."""
    if stack is None or stack is False:
        return StackMode.NONE
    if stack is True:
        return StackMode.STACK
    if stack == "percent":
        return StackMode.PERCENT
    raise ChartError(
        "stack is True, False or 'percent'",
        hint='Pass stack=True, stack=False or stack="percent".',
    )


def references(reference: ReferenceValue) -> list[float]:
    """Validate and normalize one or more finite reference values."""
    if reference is None:
        return []
    if isinstance(reference, _NUMBER_TYPES):
        items: list[object] = [reference]
    elif isinstance(reference, Sequence) and not isinstance(
        reference, (str, bytes)
    ):
        items = list(reference)
    else:
        raise ChartError(
            "reference is a number or a list of numbers",
            hint="Pass reference=100 or reference=[50, 100].",
        )
    result: list[float] = []
    for item in items:
        converted = number_of(item)
        if converted is None:
            if not isinstance(item, bool) and isinstance(item, _NUMBER_TYPES):
                raise ChartError(
                    "reference must be finite",
                    hint="Pass a finite number, not inf or nan.",
                )
            raise ChartError(
                "reference is a number or a list of numbers",
                hint="Pass reference=100 or reference=[50, 100].",
            )
        result.append(converted)
    return result


def line_path(
    points: Sequence[tuple[float, float] | None], base: float | None = None
) -> str:
    """
    The `d` of a line: `M x y L x y`, a gap (None) starts a new `M`. With
    `base` every run is a closed polygon: the line, then back along `base`.
    """
    out: list[str] = []
    run: list[tuple[float, float]] = []

    def close() -> None:
        for number, (px_, py_) in enumerate(run):
            out.append(
                f"{'L' if number else 'M'}{mk.number(px_)} {mk.number(py_)}"
            )
        if run and base is not None:
            out.extend(
                f"L{mk.number(px_)} {mk.number(base)}"
                for px_, _ in reversed(run)
            )
            out.append("Z")
        run.clear()

    for point in points:
        if point is None:
            close()
        else:
            run.append(point)
    close()
    return "".join(out)


def x_positions(axis: ser.XAxisData, layout: parts.Layout) -> list[float]:
    """Pixel x-coordinates for each point of `axis` inside `layout`."""
    count = len(axis.keys)
    if count == 1:
        return [(layout.x0 + layout.x1) / 2]
    if axis.kind is AxisKind.CATEGORY:
        return [
            layout.x0 + (layout.x1 - layout.x0) * i / (count - 1)
            for i in range(count)
        ]
    keys = [float(k) for k in axis.keys]
    scale = linear(keys[0], keys[-1], layout.x0, layout.x1)
    return [scale(k) for k in keys]


def background(width: int, height: int) -> str:
    """The chart surface background rectangle."""
    return mk.element(
        "rect",
        {
            "class_": "bc-bg",
            "width": width,
            "height": height,
            "fill": parts.color("surface"),
        },
    )


def header_and_legend(
    series: Sequence[parts.Series],
    title: str | None,
    subtitle: str | None,
    left: float,
    width: int,
) -> tuple[str, str, float]:
    """Build title/subtitle header, optional legend (2+ series), and top y."""
    head, cursor = parts.header(title, subtitle, left)
    legend_markup = ""
    legend_height = 0.0
    if len(series) >= 2:
        legend_markup, legend_height = parts.legend(
            series, left, width - 16.0, cursor + 14
        )
    top = cursor + (legend_height + 14 if legend_markup else 0) + 16
    return head, legend_markup, top


def plot_layout(
    width: int,
    height: int,
    left: float,
    top: float,
    right: float,
    bottom: float,
    *,
    message: str = "the chart is too small for its legend and title",
    hint: str = "Give a larger width and height, or drop the title or the legend.",
) -> parts.Layout:
    """Construct `Layout` and raise `ChartError` if the plot area is too small."""
    layout = parts.Layout(width, height, left, top, right, bottom)
    if layout.y1 - layout.y0 < 80 or layout.x1 - layout.x0 < 120:
        raise ChartError(message, hint=hint)
    return layout


def plot_box(layout: parts.Layout) -> dict[str, float]:
    """The rounded plot box dictionary shared by chart specs."""
    return {
        "x0": round(layout.x0, 2),
        "y0": round(layout.y0, 2),
        "x1": round(layout.x1, 2),
        "y1": round(layout.y1, 2),
    }


def crosshair(layout: parts.Layout, *, panel: int | None = None) -> str:
    """The hidden vertical crosshair line for keyboard/pointer inspection."""
    attrs: dict[str, object] = {"class_": "bc-cross"}
    if panel is not None:
        attrs["data-p"] = panel
    attrs.update(
        {
            "hidden": True,
            "x1": layout.x0,
            "x2": layout.x0,
            "y1": layout.y0,
            "y2": layout.y1,
            "stroke": parts.color("axis"),
            "stroke-width": 1,
        }
    )
    return mk.element("line", attrs)


def hit_area(
    layout: parts.Layout,
    *,
    aria_label: str = "Chart data, use the arrow keys",
    panel: int | None = None,
) -> str:
    """The transparent interactive hit rectangle covering the plot area."""
    attrs: dict[str, object] = {"class_": "bc-hit"}
    if panel is not None:
        attrs["data-p"] = panel
    attrs.update(
        {
            "tabindex": 0,
            "role": "application",
            "aria-label": aria_label,
            "x": layout.x0,
            "y": layout.y0,
            "width": layout.x1 - layout.x0,
            "height": layout.y1 - layout.y0,
            "fill": "transparent",
        }
    )
    return mk.element("rect", attrs)


def scale_note(x: float, subtitle: str | None, text: str) -> str:
    """The hidden note shown by the script when series are toggled."""
    return parts.label(
        x,
        58 if subtitle else 34,
        text,
        anchor="end",
        hidden=True,
        class_="bc-note",
    )


def clip_defs(clip_id: str, layout: parts.Layout, pad: float = 8.0) -> str:
    """The `<defs><clipPath>` block clipping marks to the plot area."""
    return mk.element(
        "defs",
        {},
        mk.element(
            "clipPath",
            {"id": clip_id},
            mk.element(
                "rect",
                {
                    "x": layout.x0 - pad,
                    "y": layout.y0 - pad,
                    "width": layout.x1 - layout.x0 + 2 * pad,
                    "height": layout.y1 - layout.y0 + 2 * pad,
                },
            ),
        ),
    )


def plot_chrome(
    layout: parts.Layout,
    *,
    clip_id: str,
    note: str,
    subtitle: str | None,
    crosshair_line: bool = True,
    clip_pad: float = 8.0,
) -> list[str]:
    """Shared interactive chrome elements: optional crosshair, hit area, note, clipPath."""
    elements: list[str] = []
    if crosshair_line:
        elements.append(crosshair(layout))
    elements.extend(
        [
            hit_area(layout),
            scale_note(layout.x1, subtitle, note),
            clip_defs(clip_id, layout, pad=clip_pad),
        ]
    )
    return elements

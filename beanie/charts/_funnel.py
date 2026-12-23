"""Funnel charts: horizontal bars, one per step, on one blue ramp."""

from __future__ import annotations

from typing import Any

from beanie.charts import _data as data_
from beanie.charts import _frame as frame
from beanie.charts import _markup as mk
from beanie.charts import _parts as parts
from beanie.charts import _series as ser
from beanie.charts._chart import Chart
from beanie.charts._kinds import AxisKind, ChartKind, SeriesRole
from beanie.charts._scale import value_decimals
from beanie.charts._tokens import MAX_NAME, MAX_TIP
from beanie.exceptions import ChartError

MAX_STEPS = 20
_LABEL_CHARS = 28
_RAMP_FIRST = 3  # no lighter than step 300 of the ramp on a light page
_RAMP_LAST = 7


def build(
    data: Any,
    x: str,
    y: str,
    *,
    accent: str | None,
    title: str | None,
    subtitle: str | None,
    width: int,
    height: int,
) -> Chart:
    ser.check_size(width, height)
    columns = data_.to_columns(data)
    # the full names are the keys (accent, spec, table): they are cut only
    # where they are drawn
    names = [
        "" if v is None else mk.clean(v, MAX_TIP)
        for v in data_.column(columns, x)
    ]
    raw = data_.numbers(data_.column(columns, y), y)
    if not names:
        raise ChartError(
            "a funnel needs steps, the data has no steps",
            hint="Pass data with one row for each step.",
        )
    if len(names) > MAX_STEPS:
        raise ChartError(
            f"a funnel shows at most {MAX_STEPS} steps, the data has "
            f"{len(names)}",
            hint="Group the steps in the query, then draw the result.",
        )
    if any(v is None for v in raw):
        raise ChartError(
            "a funnel needs a number for every step",
            hint="Give every step a number in the y column.",
        )
    values = [float(v) for v in raw if v is not None]
    if any(v < 0 for v in values):
        raise ChartError(
            "a funnel needs numbers at or above zero",
            hint="Remove the negative numbers first.",
        )
    tokens = _tokens(names, accent)

    # -- the texts ----------------------------------------------------------
    first = values[0]
    decimals = value_decimals([values])
    shown = [_shown(v, decimals) for v in values]
    labels = [
        shown[0],
        *[
            f"{shown[i]} ({mk.number(round(100 * values[i] / first, 1))}%)"
            if first
            else shown[i]
            for i in range(1, len(values))
        ],
    ]
    tips = [_tip(names, values, shown, i) for i in range(len(values))]

    # -- the layout ---------------------------------------------------------
    left = min(
        300.0,
        max(
            120.0,
            16
            + parts.estimate_width(
                mk.clean(max(names, key=len), _LABEL_CHARS), 13
            )
            + 14,
        ),
    )
    right = 24 + parts.estimate_width(max(labels, key=len), 13) + 8
    head, cursor = parts.header(title, subtitle, left)
    layout = frame.plot_layout(
        width,
        height,
        left,
        cursor + 16,
        width - right,
        height - 24.0,
        message="the chart is too small for its title",
        hint="Give a larger width or height, or drop the title.",
    )
    band = (layout.y1 - layout.y0) / len(values)
    thickness = min(band * 0.72, 56.0)
    top = max(values)

    spec = {
        "v": 1,
        "type": ChartKind.FUNNEL,
        "w": width,
        "h": height,
        "plot": frame.plot_box(layout),
        "x": {"kind": AxisKind.CATEGORY, "labels": names},
        "series": [
            {
                "name": mk.clean(y, MAX_NAME),
                "role": SeriesRole.PLAIN,
                "color": "seq",
                "values": [round(v, 6) for v in values],
            }
        ],
    }

    # -- the marks ----------------------------------------------------------
    rects = []
    texts = []
    for i, value in enumerate(values):
        middle = layout.y0 + band * (i + 0.5)
        length = (value / top) * (layout.x1 - layout.x0) if top else 0.0
        rects.append(
            mk.element(
                "rect",
                {
                    "class_": "bc-bar bc-step",
                    "data-i": i,
                    "data-tip": mk.clean(tips[i], MAX_TIP),
                    "x": layout.x0,
                    "y": middle - thickness / 2,
                    "width": length,
                    "height": thickness,
                    "rx": 3,
                    "fill": parts.color(tokens[i]),
                },
            )
        )
        texts.append(
            parts.label(
                layout.x0 - 12,
                middle + 5,
                names[i],
                size=13,
                fill="ink2",
                anchor="end",
                limit=_LABEL_CHARS,
                class_="bc-fn-name",
            )
        )
        texts.append(
            parts.label(
                layout.x0 + length + 8,
                middle + 5,
                labels[i],
                size=13,
                weight=700,
                fill="ink",
                class_="bc-fn-value",
            )
        )
    body = [
        frame.background(width, height),
        head,
        mk.element(
            "path",
            {
                "class_": "bc-axisline",
                "d": f"M{mk.number(layout.x0)} {mk.number(layout.y0)}V{mk.number(layout.y1)}",
                "stroke": parts.color("axis"),
                "stroke-width": 1,
                "fill": "none",
            },
        ),
        mk.element("g", {"class_": "bc-plot"}, "".join(rects)),
        mk.element("g", {"class_": "bc-fn-labels"}, "".join(texts)),
        frame.hit_area(layout, aria_label="Funnel steps, use the arrow keys"),
    ]
    series = parts.Series(
        mk.clean(y, MAX_NAME),
        "seq",
        SeriesRole.PLAIN,
        [round(v, 6) for v in values],
    )
    return Chart(
        kind=ChartKind.FUNNEL,
        title=title or "",
        description=(
            f"Funnel chart, {len(values)} steps, from "
            f"{mk.clean(names[0], _LABEL_CHARS)} to "
            f"{mk.clean(names[-1], _LABEL_CHARS)}."
        ),
        width=width,
        height=height,
        body="".join(body),
        spec=spec,
        table=parts.table(
            title or "Chart data",
            x,
            names,
            [series],
            value_decimals([values]),
            "",
            "",
        ),
    )


def _tokens(names: list[str], accent: str | None) -> list[str]:
    """One color token per step: the ramp, or one accent over gray."""
    if accent is not None:
        if accent not in names:
            known = ", ".join(mk.clean(n, 30) for n in names)
            raise ChartError(
                f"accent {mk.clean(accent, 40)!r} is not a step (steps: "
                f"{known})",
                hint="Pass the name of a step that the data has.",
            )
        return ["accent" if name == accent else "ctx" for name in names]
    count = len(names)
    if count == 1:
        return [f"seq-{(_RAMP_FIRST + _RAMP_LAST) // 2}"]
    span = _RAMP_LAST - _RAMP_FIRST
    return [
        f"seq-{_RAMP_FIRST + round(span * i / (count - 1))}"
        for i in range(count)
    ]


def _tip(
    names: list[str], values: list[float], shown: list[str], i: int
) -> str:
    text = f"{names[i]}: {shown[i]}"
    if i == 0 or not values[0]:
        return text
    of_first = mk.number(round(100 * values[i] / values[0], 1))
    text += f", {of_first}% of the first step"
    if values[i - 1]:
        of_previous = mk.number(round(100 * values[i] / values[i - 1], 1))
        text += f", {of_previous}% of the previous step"
    return text


def _shown(value: float, decimals: int) -> str:
    """A value with the decimals of the table, without trailing zeros."""
    text = f"{value:.{decimals}f}"
    if decimals:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text

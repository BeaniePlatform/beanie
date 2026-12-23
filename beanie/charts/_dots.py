"""The radius of the dots of the charts: bigger when the points have room,
smaller when they crowd, never below the minimum size for each chart type.

One rule for every chart that draws dots: the radius is a share of the room
one point has, held between two limits. The room is a length: for a scatter
the side of the square that one point gets of the plot, for a line the width
of the plot per point. A bubble is not here: its radius is its data.
"""

from __future__ import annotations

import math

from beanie._numbers import number_of
from beanie.charts import _markup as mk
from beanie.exceptions import ChartError

# How much of its room a dot may take: with this share a dot covers at most
# about a fifth of the cell that belongs to it (pi * 0.25 ** 2 = 0.196).
SHARE = 0.25

# The limits of the radius, in units of the figure: the low one is the size
# the dots had before, the high one is twice that.
SCATTER_LOW, SCATTER_HIGH = 4.0, 8.0
LINE_LOW, LINE_HIGH = 3.0, 6.0
PANEL_LOW, PANEL_HIGH = 2.5, 5.0

# The dot under the pointer is drawn this much bigger by the stylesheet
# (`.bc-dot.bc-hot`); the margin of a plot keeps that size inside.
HOVER_GROWTH = 1.3


# The largest radius a caller may ask for with `point_size`.
MAX_POINT_SIZE = 20.0


def check_point_size(value: object) -> float | None:
    """The `point_size` argument: None (automatic) or a radius above 0 and at
    most `MAX_POINT_SIZE`, in units of the figure. Anything else, a bool and
    a number as text included, is a `ChartError`."""
    if value is None:
        return None
    if (
        not isinstance(value, int | float)
        or number_of(value) is None
        or not 0 < value <= MAX_POINT_SIZE
    ):
        raise ChartError(
            "point_size is a radius above 0 and at most "
            f"{MAX_POINT_SIZE:g}, or None for the automatic size, not "
            f"{mk.clean(repr(value), 20)}",
            hint="Pass a radius such as point_size=4, or None for the automatic size.",
        )
    return float(value)


def point_radius(spacing: float, low: float, high: float) -> float:
    """The radius for a dot that has `spacing` units of room."""
    return min(high, max(low, SHARE * spacing))


def scatter_radius(count: int, width: float, height: float) -> float:
    """Dots of a scatter: `count` points share a plot of width x height."""
    return point_radius(
        math.sqrt(width * height / max(count, 1)), SCATTER_LOW, SCATTER_HIGH
    )


def line_radius(count: int, width: float) -> float:
    """Dots of a line or an area: `count` points share the plot width."""
    return point_radius(width / max(count, 1), LINE_LOW, LINE_HIGH)


def panel_radius(count: int, width: float) -> float:
    """Dots of one panel of small multiples."""
    return point_radius(width / max(count, 1), PANEL_LOW, PANEL_HIGH)

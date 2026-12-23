"""Scales and "nice" ticks.

The rule of the ticks: the
script of the browser uses the same one: the step is the first of 1, 2, 2.5,
5 times a power of ten that gives at most six intervals, the maximum is
rounded up to the step, the minimum is zero (floor `zero`) or rounded down to
the step (floor `data`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from beanie.charts._kinds import AxisFloor
from beanie.exceptions import ChartError

Scale = Callable[[float], float]

MAX_INTERVALS = 6
_MULTIPLIERS = (1.0, 2.0, 2.5, 5.0)


@dataclass(frozen=True)
class Axis:
    """A value axis: the scale and its ticks."""

    minimum: float
    maximum: float
    step: float
    decimals: int

    @property
    def ticks(self) -> list[float]:
        count = round(_rel((self.maximum - self.minimum) / self.step))
        return [
            _rel(self.minimum + index * self.step)
            for index in range(count + 1)
        ]


def _rel(value: float) -> float:
    """`value` rounded to 12 significant digits (zero stays zero)."""
    return float(f"{value:.12g}")


def value_decimals(series: Sequence[Sequence[float | None]]) -> int:
    """
    How many decimals the tooltip, the table and the labels write: 0 when
    every number is whole, 1 or 2 for ordinary numbers, and more (at most
    6) so that a small number keeps two significant digits and is never
    shown as zero.
    """
    numbers = [v for values in series for v in values if v is not None]
    result = 0
    for decimals in (0, 1):
        if all(round(v, 2) == round(v, decimals) for v in numbers):
            break
    else:
        decimals = 2
    result = decimals
    for value in numbers:
        if value == 0:
            continue
        full = min(6, max(0, 1 - math.floor(math.log10(abs(value)))))
        needed = next(
            d for d in range(full + 1) if round(value, d) == round(value, full)
        )
        result = max(result, needed)
    return result


def decimals_of(step: float) -> int:
    """The number of decimals that writes `step` exactly (at most six)."""
    for decimals in range(7):
        if math.isclose(
            round(step, decimals), step, rel_tol=1e-9, abs_tol=0.0
        ):
            return decimals
    return 6


def nice_axis(
    low: float, high: float, floor: AxisFloor = AxisFloor.ZERO
) -> Axis:
    """
    The axis for values from `low` to `high`. With `floor` equal to
    `AxisFloor.ZERO` zero is always on the axis (the minimum is zero or
    below, the maximum is zero or above); with `AxisFloor.DATA` it is
    rounded down to the step.
    """
    if not isinstance(floor, AxisFloor):
        raise ChartError(
            f"floor must be AxisFloor.ZERO or AxisFloor.DATA, not {floor!r}",
            hint="Pass AxisFloor.ZERO or AxisFloor.DATA.",
        )
    low, high = min(low, high), max(low, high)
    if floor is AxisFloor.ZERO:
        # zero stays on the axis whatever the sign of the numbers
        low = min(low, 0.0)
        high = max(high, 0.0)
    span = high - low
    if span <= 0:
        span = abs(high) or 1.0
        high = low + span
    exponent = math.floor(math.log10(span / MAX_INTERVALS)) - 1
    while True:
        for multiplier in _MULTIPLIERS:
            step = multiplier * 10.0**exponent
            maximum = math.ceil(_rel(high / step)) * step
            minimum = (
                low
                if floor is AxisFloor.ZERO and low >= 0.0
                else math.floor(_rel(low / step)) * step
            )
            if _rel((maximum - minimum) / step) <= MAX_INTERVALS:
                if not math.isclose(
                    round(step, 6), step, rel_tol=1e-9, abs_tol=0.0
                ):
                    raise ChartError(
                        "the numbers need more than 6 decimals on the axis "
                        "(a range that is tiny next to the size of the "
                        "numbers); scale the data first",
                        hint="Multiply or divide the numbers so the range is not tiny next to their size.",
                    )
                return Axis(
                    minimum=_rel(minimum),
                    maximum=_rel(maximum),
                    step=_rel(step),
                    decimals=decimals_of(_rel(step)),
                )
        exponent += 1


def linear(
    domain_low: float,
    domain_high: float,
    range_low: float,
    range_high: float,
) -> Scale:
    """A function that maps a value of the domain to the range."""
    span = domain_high - domain_low

    def scale(value: float) -> float:
        if span == 0:
            return (range_low + range_high) / 2
        return range_low + (value - domain_low) / span * (
            range_high - range_low
        )

    return scale

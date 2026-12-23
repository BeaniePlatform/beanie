"""From the data to series: one value per x, in the order of the x values."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from beanie.charts import _data as data_
from beanie.charts import _markup as mk
from beanie.charts._kinds import AxisKind, SeriesRole
from beanie.charts._parts import Series
from beanie.charts._tokens import MAX_NAME, MAX_POINTS, MAX_SERIES
from beanie.exceptions import ChartError

OTHER = "Other"  # the name of the series that folds the smallest groups


@dataclass
class XAxisData:
    """The x values of a chart, unique and in drawing order."""

    kind: AxisKind
    keys: list[float | str]  # timestamps, numbers or category names
    labels: list[str]  # short text for the axis
    tips: list[str]  # long text for the tooltip


def check_size(width: int, height: int) -> None:
    for name, value in (("width", width), ("height", height)):
        if not isinstance(value, int) or isinstance(value, bool):
            raise ChartError(
                f"{name} must be a whole number of pixels",
                hint="Pass a whole number such as 1000.",
            )
        if not 200 <= value <= 4000:
            raise ChartError(
                f"{name} must be from 200 to 4000 pixels",
                hint="Pass a number from 200 to 4000.",
            )


def split_series(
    columns: data_.Columns,
    x: str,
    y: str | Sequence[str],
    color: str | None,
) -> tuple[XAxisData, list[tuple[str, dict[Any, float | None]]]]:
    """
    The x axis data and the series as (name, {x key: value}). `y` is a name
    or a list of names (one series each), or with `color` one name and the
    column whose values make the series. More than eight series from a
    `color` column fold into one `Other` series (the sum).
    """
    x_values = data_.column(columns, x)
    kind = data_.x_kind(x_values, x)
    keys = [_key(value, kind, x) for value in x_values]
    named: list[tuple[str, dict[Any, float | None]]] = []
    if color is None:
        if isinstance(y, str):
            names = [y]
        elif isinstance(y, Sequence) and not isinstance(y, bytes):
            names = list(y)
        else:
            raise ChartError(
                "y must be a column name string or a list of column names, "
                f"got {type(y).__name__}",
                hint='Pass the name of the column to draw, for example y="revenue".',
            )
        if not names:
            raise ChartError(
                "y needs at least one column name",
                hint='Pass the name of the column to draw, for example y="revenue".',
            )
        if not all(isinstance(name, str) for name in names):
            raise ChartError(
                "every entry of y must be a column name string",
                hint='Pass column names as text, for example y=["revenue", "cost"].',
            )
        if len({str(name) for name in names}) != len(names):
            raise ChartError(
                "y lists the same column twice; a series needs its own column",
                hint="List each column once.",
            )
        if len(names) > MAX_SERIES:
            raise ChartError(
                f"a chart shows at most {MAX_SERIES} series, y has {len(names)}",
                hint="Draw fewer columns, or group the data in the query.",
            )
        for name in names:
            values = data_.numbers(data_.column(columns, name), name)
            named.append((str(name), _by_key(keys, values, str(name))))
    else:
        if not isinstance(y, str):
            raise ChartError(
                "with color, y is one column name",
                hint="Pass one column name as y, or remove color.",
            )
        values = data_.numbers(data_.column(columns, y), y)
        groups = data_.column(columns, color)
        order: list[str] = []
        seen: dict[str, tuple[bool, bool, str]] = {}
        for group in groups:
            name = mk.plain("" if group is None else group)
            who = (group is None, isinstance(group, str), str(group))
            if seen.setdefault(name, who) != who:
                raise ChartError(
                    f"two different groups of {color!r} have the same name "
                    f"{mk.clean(name, MAX_NAME)!r} (a text and a number, or a missing "
                    "value and an empty text)",
                    hint="Give the groups different texts, or turn them into "
                    "one type in the query first.",
                )
            if name not in order:
                order.append(name)
        split: dict[str, tuple[list[Any], list[float | None]]] = {
            name: ([], []) for name in order
        }
        for group, key, value in zip(groups, keys, values, strict=True):
            name = mk.plain("" if group is None else group)
            split[name][0].append(key)
            split[name][1].append(value)
        for name in order:
            named.append((name, _by_key(*split[name], name)))
        if len(named) > MAX_SERIES:
            named = _fold(named)
    if len(set(keys)) > MAX_POINTS:
        raise ChartError(
            f"a chart shows at most {MAX_POINTS} points per series, the data "
            f"has {len(set(keys))}; group or sample it in the query first",
            hint="Group or sample the data in the query, then draw the result.",
        )
    axis = _x_axis(x_values, keys, kind)
    return axis, named


def _key(value: Any, kind: AxisKind, name: str) -> float | str:
    if kind is AxisKind.TIME:
        return data_.timestamp(value)
    if kind is AxisKind.NUMBER:
        # the same bounds as a y value: a number beyond them is a ChartError
        number = data_.numbers([value], name)[0]
        if number is None:
            raise ChartError(
                f"the column {mk.clean(name, 80)!r} holds a number that is "
                "not a number (NaN)",
                hint="Remove the rows with a NaN in this column first.",
            )
        return number
    return mk.plain(value)


def _by_key(
    keys: Sequence[Any], values: Sequence[float | None], name: str
) -> dict[Any, float | None]:
    result: dict[Any, float | None] = {}
    for key, value in zip(keys, values, strict=True):
        if key in result:
            raise ChartError(
                f"the series {mk.clean(name, 40)!r} has the same x value "
                "twice; group the data first",
                hint="Group the data in the query so each x value has one row for each series.",
            )
        result[key] = value
    return result


def _fold(
    named: list[tuple[str, dict[Any, float | None]]],
) -> list[tuple[str, dict[Any, float | None]]]:
    ranked = sorted(
        named,
        key=lambda item: (
            -sum(abs(v) for v in item[1].values() if v is not None)
        ),
    )
    keep = ranked[: MAX_SERIES - 1]
    rest = ranked[MAX_SERIES - 1 :]
    other: dict[Any, float | None] = {}
    for _, values in rest:
        for key, value in values.items():
            if value is not None:
                other[key] = (other.get(key) or 0.0) + value
            else:
                other.setdefault(key, None)
    kept_names = {name for name, _ in keep}
    if "Other" in kept_names:
        raise ChartError(
            f"the group {OTHER!r} is one of the largest, and the smaller "
            "groups would be folded into a series with the same name",
            hint=f"Rename the group, or keep at most {MAX_SERIES} groups.",
        )
    ordered = [item for item in named if item[0] in kept_names]
    return [*ordered, (OTHER, other)]


def _x_axis(
    x_values: Sequence[Any], keys: Sequence[float | str], kind: AxisKind
) -> XAxisData:
    first: dict[Any, Any] = {}
    for original, key in zip(x_values, keys, strict=True):
        first.setdefault(key, original)
    ordered = sorted(first) if kind is not AxisKind.CATEGORY else list(first)
    originals = [first[key] for key in ordered]
    if kind is AxisKind.TIME:
        dates: list[dt.date | dt.datetime] = originals
        labels, tips = data_.time_labels(dates)
    elif kind is AxisKind.NUMBER:
        labels = tips = [mk.number(float(key)) for key in ordered]
    else:
        labels = tips = [mk.clean(key) for key in ordered]
    return XAxisData(kind, ordered, labels, tips)


def aligned(
    axis: XAxisData, named: list[tuple[str, dict[Any, float | None]]]
) -> list[list[float | None]]:
    """The values of every series in the order of the x keys."""
    return [[values.get(key) for key in axis.keys] for _, values in named]


def pick_tokens(
    names: Sequence[str], accent: str | None
) -> list[tuple[str, SeriesRole]]:
    """The color token and the role of every series."""
    if accent is not None and accent not in names:
        known = ", ".join(mk.clean(n, 30) for n in names)
        raise ChartError(
            f"accent {mk.clean(accent, 40)!r} is not a series (series: {known})",
            hint="Pass the name of a series that the chart draws.",
        )
    if len(names) == 1:
        return [("accent", SeriesRole.ACCENT)]
    if accent is not None:
        return [
            ("accent", SeriesRole.ACCENT)
            if name == accent
            else ("ctx", SeriesRole.CONTEXT)
            for name in names
        ]
    tokens: list[tuple[str, SeriesRole]] = []
    for index, name in enumerate(names):
        if name == "Other" and index == MAX_SERIES - 1:
            tokens.append(("other", SeriesRole.PLAIN))
        else:
            tokens.append((f"s{index + 1}", SeriesRole.PLAIN))
    return tokens


def make_series(
    names: Sequence[str],
    values: Sequence[Sequence[float | None]],
    accent: str | None,
) -> list[Series]:
    picked = pick_tokens(names, accent)
    return [
        Series(name, token, role, list(vals))
        for name, (token, role), vals in zip(
            names, picked, values, strict=True
        )
    ]


def shares(series: Sequence[Series]) -> list[Series]:
    """
    Copies of the series with every value as a percent of the total of its
    x (a total of zero gives zero). A gap stays a gap.
    """
    count = len(series[0].values)
    totals = [sum(s.values[i] or 0.0 for s in series) for i in range(count)]
    return [
        Series(
            s.name,
            s.token,
            s.role,
            [
                None
                if value is None
                else (0.0 if totals[i] == 0 else 100.0 * value / totals[i])
                for i, value in enumerate(s.values)
            ],
        )
        for s in series
    ]

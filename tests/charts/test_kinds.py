"""BEANI-2348 S6b: the kinds of charts and of x axes are enums. `ChartKind`
names what a chart is; `AxisKind` the kind of its x values. The words that
the page and the script read stay the same."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from beanie import charts
from beanie.charts import ChartKind
from beanie.charts import _data as data_
from beanie.charts._kinds import AxisKind
from beanie.exceptions import ChartError
from tests.charts.helpers import parse_spec

pytestmark = pytest.mark.unit

DAYS = [dt.date(2026, 9, 1) + dt.timedelta(days=i) for i in range(5)]
ROWS = [
    {"day": day, "revenue": 100.0 + 10 * i, "orders": 5 + i}
    for i, day in enumerate(DAYS)
]
GROUPS = [
    {"g": g, "t": d, "v": float(i)}
    for g in ("a", "b")
    for i, d in enumerate(DAYS)
]


def test_the_chart_kinds_and_their_words() -> None:
    assert [(k.name, k.value) for k in ChartKind] == [
        ("LINE", "line"),
        ("AREA", "area"),
        ("BAR", "bar"),
        ("BARH", "barh"),
        ("HISTOGRAM", "histogram"),
        ("FUNNEL", "funnel"),
        ("HEATMAP", "heatmap"),
        ("SCATTER", "scatter"),
        ("BUBBLE", "bubble"),
        ("MULTIPLES", "multiples"),
    ]


def test_the_axis_kinds_and_their_words() -> None:
    assert [(k.name, k.value) for k in AxisKind] == [
        ("TIME", "time"),
        ("NUMBER", "number"),
        ("CATEGORY", "category"),
    ]


def test_x_kind_answers_a_member() -> None:
    assert data_.x_kind(DAYS, "x") is AxisKind.TIME
    assert data_.x_kind([1, 2.5], "x") is AxisKind.NUMBER
    assert data_.x_kind(["a"], "x") is AxisKind.CATEGORY


def test_every_function_builds_a_chart_with_its_kind() -> None:
    data = ROWS
    heat = [{"a": a, "b": b, "n": a * b} for a in range(3) for b in range(3)]
    steps = [{"step": "visit", "n": 100}, {"step": "buy", "n": 20}]
    made = {
        ChartKind.LINE: charts.line(data, "day", "revenue"),
        ChartKind.AREA: charts.area(data, "day", "revenue"),
        ChartKind.BAR: charts.bar(data, "day", "revenue"),
        ChartKind.BARH: charts.barh(data, "day", "revenue"),
        ChartKind.HISTOGRAM: charts.histogram(data, "revenue"),
        ChartKind.SCATTER: charts.scatter(data, "orders", "revenue"),
        ChartKind.BUBBLE: charts.scatter(
            data, "orders", "revenue", size="revenue"
        ),
        ChartKind.HEATMAP: charts.heatmap(heat, "a", "b", "n"),
        ChartKind.FUNNEL: charts.funnel(steps, "step", "n"),
        ChartKind.MULTIPLES: charts.multiples(GROUPS, "t", "v", by="g"),
    }
    for kind, chart in made.items():
        assert chart.kind is kind
        assert spec_type(chart) == kind.value


def spec_type(chart: charts.Chart) -> str:
    return str(parse_spec(chart.html())["type"])


def test_the_page_still_reads_the_words() -> None:
    chart = charts.line(ROWS, "day", "revenue")
    assert 'data-beanie-chart="line"' in chart.html()
    spec = parse_spec(chart.html())
    assert spec["x"]["kind"] == "time"


@pytest.mark.parametrize(
    "kind", [ChartKind.LINE, ChartKind.AREA, ChartKind.BAR]
)
def test_multiples_takes_the_three_members(kind: ChartKind) -> None:
    chart = charts.multiples(GROUPS, "t", "v", by="g", kind=kind)
    assert parse_spec(chart.html())["kind"] == kind.value


@pytest.mark.parametrize(
    "kind",
    [
        "bar",
        "pie",
        None,
        *[
            kind
            for kind in ChartKind
            if kind not in (ChartKind.LINE, ChartKind.AREA, ChartKind.BAR)
        ],
    ],
)
def test_multiples_refuses_the_rest_with_a_hint(kind: Any) -> None:
    with pytest.raises(ChartError) as caught:
        charts.multiples(GROUPS, "t", "v", by="g", kind=kind)
    assert caught.value.beanie_hint is not None
    assert "ChartKind.BAR" in caught.value.beanie_hint


def test_internal_mode_floor_and_role_enums_exist_with_expected_words() -> (
    None
):
    from enum import StrEnum

    from beanie.charts import _frame, _scale
    from beanie.charts import _series as ser
    from beanie.charts._kinds import AxisFloor, SeriesRole, StackMode

    assert issubclass(AxisFloor, StrEnum)
    assert issubclass(StackMode, StrEnum)
    assert issubclass(SeriesRole, StrEnum)

    assert [(m.name, m.value) for m in AxisFloor] == [
        ("ZERO", "zero"),
        ("DATA", "data"),
    ]
    assert [(m.name, m.value) for m in StackMode] == [
        ("NONE", "none"),
        ("STACK", "stack"),
        ("PERCENT", "percent"),
    ]
    assert [(m.name, m.value) for m in SeriesRole] == [
        ("ACCENT", "accent"),
        ("CONTEXT", "context"),
        ("PLAIN", "plain"),
    ]

    single_picked = ser.pick_tokens(["only"], accent=None)
    assert single_picked == [("accent", SeriesRole.ACCENT)]
    assert single_picked[0][1] is SeriesRole.ACCENT

    accent_picked = ser.pick_tokens(["a", "b"], accent="a")
    assert accent_picked[0][1] is SeriesRole.ACCENT
    assert accent_picked[1][1] is SeriesRole.CONTEXT

    plain_picked = ser.pick_tokens(["a", "b"], accent=None)
    assert plain_picked[0][1] is SeriesRole.PLAIN
    assert plain_picked[1][1] is SeriesRole.PLAIN

    built_series = ser.make_series(["a", "b"], [[1.0], [2.0]], accent="a")
    assert built_series[0].role is SeriesRole.ACCENT
    assert built_series[1].role is SeriesRole.CONTEXT

    assert _scale.nice_axis(10.0, 20.0, AxisFloor.ZERO).minimum == 0.0
    assert _scale.nice_axis(10.0, 20.0, AxisFloor.DATA).minimum == 10.0
    bad_floors: tuple[Any, ...] = ("bogus", "zero", None)
    for bad_floor in bad_floors:
        with pytest.raises(ChartError) as caught_floor:
            _scale.nice_axis(10.0, 20.0, bad_floor)
        assert caught_floor.value.beanie_hint is not None

    assert _frame.stack_mode(None) is StackMode.NONE
    assert _frame.stack_mode(False) is StackMode.NONE
    assert _frame.stack_mode(True) is StackMode.STACK
    assert _frame.stack_mode("percent") is StackMode.PERCENT
    with pytest.raises(ChartError) as caught_stack:
        _frame.stack_mode("bogus")
    assert caught_stack.value.beanie_hint is not None

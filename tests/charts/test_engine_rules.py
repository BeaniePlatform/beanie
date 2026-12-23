"""BEANI-2342: the rules the notebook and the query pages share with the
engine, one test each, through the real engine."""

from __future__ import annotations

import datetime as dt

import pytest

from beanie import charts
from beanie.exceptions import ChartError

pytestmark = pytest.mark.unit


def test_a_nan_value_is_a_gap_not_an_error() -> None:
    rows = [{"k": "a", "v": 1.0}, {"k": "b", "v": float("nan")}]
    gap = [{"k": "a", "v": 1.0}, {"k": "b", "v": None}]
    got = charts.bar(rows, "k", "v")
    assert got.html(id="a") == charts.bar(gap, "k", "v").html(id="a")


def test_a_value_above_1e15_is_refused_and_1e15_is_not():
    charts.bar([{"k": "a", "v": 1e15}], "k", "v")
    with pytest.raises(ChartError, match="scale the data first") as caught:
        charts.bar([{"k": "a", "v": 1.0001e15}], "k", "v")
    assert caught.value.beanie_hint


def test_a_nonzero_value_below_1e_6_is_refused_and_1e_6_and_zero_are_not():
    charts.bar([{"k": "a", "v": 1.0}, {"k": "b", "v": 1e-6}], "k", "v")
    charts.bar([{"k": "a", "v": 0}, {"k": "b", "v": 1.0}], "k", "v")
    with pytest.raises(ChartError, match="scale the data first"):
        charts.bar([{"k": "a", "v": 1e-7}], "k", "v")


def test_a_time_x_is_sorted():
    days = [dt.date(2026, 1, d) for d in (3, 1, 2)]
    shuffled = [{"d": d, "v": float(d.day)} for d in days]
    ordered = sorted(shuffled, key=lambda r: r["d"])
    got = charts.line(shuffled, "d", "v")
    assert got.html(id="a") == charts.line(ordered, "d", "v").html(id="a")


def test_a_number_x_is_sorted_and_a_category_x_keeps_its_order():
    shuffled = [{"x": x, "v": 1.0} for x in (30, 10, 20)]
    ordered = [{"x": x, "v": 1.0} for x in (10, 20, 30)]
    got = charts.line(shuffled, "x", "v")
    assert got.html(id="a") == charts.line(ordered, "x", "v").html(id="a")
    kept = charts.bar([{"x": x, "v": 1.0} for x in ("b", "a")], "x", "v")
    assert kept.html().index(">b<") < kept.html().index(">a<")


def test_bars_stop_at_200_and_lines_at_2000():
    charts.bar([{"k": str(i), "v": 1.0} for i in range(200)], "k", "v")
    with pytest.raises(ChartError, match="at most 200 bars") as caught:
        charts.bar([{"k": str(i), "v": 1.0} for i in range(201)], "k", "v")
    assert caught.value.beanie_hint
    charts.line([{"i": i, "v": 1.0} for i in range(2000)], "i", "v")
    with pytest.raises(ChartError, match="at most 2000 points"):
        charts.line([{"i": i, "v": 1.0} for i in range(2001)], "i", "v")

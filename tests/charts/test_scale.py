"""Unit tests for value axis scaling, tick intervals, floors, and value decimals."""

from __future__ import annotations

import pytest

from beanie import charts
from beanie.exceptions import ChartError
from tests.charts.helpers import classes, parse_spec, parse_xml

pytestmark = pytest.mark.unit


def _axis_info(low: float, high: float, floor: str) -> dict[str, object]:
    if floor == "zero":
        rows = [{"k": "a", "v": low}, {"k": "b", "v": high}]
        chart = charts.bar(rows, "k", "v")
    else:
        rows = [{"x": 1, "y": low}, {"x": 2, "y": high}]
        chart = charts.scatter(rows, "x", "y")
    spec = parse_spec(chart.html())["y"]
    labels = [t.text or "" for t in classes(parse_xml(chart.svg()), "bc-yt")]
    ticks = [float(label.replace(",", "")) for label in labels]
    step = ticks[1] - ticks[0] if len(ticks) >= 2 else 0.0
    decimals = max(
        (len(label.split(".")[1]) if "." in label else 0) for label in labels
    )
    return {
        "min": spec["min"],
        "max": spec["max"],
        "ticks": ticks,
        "labels": labels,
        "step": step,
        "decimals": decimals,
    }


@pytest.mark.parametrize(
    "low,high,floor,minimum,maximum,step,decimals",
    [
        (0, 450, "zero", 0, 500, 100, 0),
        (0, 176, "zero", 0, 200, 50, 0),
        (40, 430, "zero", 0, 500, 100, 0),
        (0, 1, "zero", 0, 1, 0.2, 1),
        (0, 2.4, "zero", 0, 2.5, 0.5, 1),
        (103, 187, "data", 100, 200, 20, 0),
        (-30, 90, "zero", -50, 100, 25, 0),
        (5, 5, "zero", 0, 5, 1, 0),
        (0, 0, "zero", 0, 1, 0.2, 1),
        (0, 0.013, "zero", 0, 0.015, 0.0025, 4),
        (0, 123456, "zero", 0, 125000, 25000, 0),
    ],
)
def test_nice_axis(low, high, floor, minimum, maximum, step, decimals):
    axis = _axis_info(low, high, floor)
    assert axis["min"] == pytest.approx(minimum)
    assert axis["max"] == pytest.approx(maximum)
    assert axis["step"] == pytest.approx(step)
    assert axis["decimals"] == decimals


def test_ticks_run_from_minimum_to_maximum_by_step():
    axis = _axis_info(0, 450, "zero")
    assert axis["labels"] == ["0", "100", "200", "300", "400", "500"]
    assert len(_axis_info(-30, 90, "zero")["ticks"]) == 7


def test_at_most_six_intervals_for_many_inputs():
    for high in (0.7, 3, 9.9, 42, 99, 101, 777, 5000, 123456):
        axis = _axis_info(0, high, "zero")
        assert len(axis["ticks"]) - 1 <= 6
        assert axis["max"] >= high


def test_reversed_data_order_produces_same_axis():
    assert _axis_info(450, 0, "zero")["max"] == pytest.approx(500)


def test_the_largest_allowed_numbers_give_an_axis():
    axis = _axis_info(-1e15, 1e15, "zero")
    assert axis["max"] >= 1e15
    assert axis["min"] <= -1e15


@pytest.mark.parametrize(
    "low,high",
    [
        (0, 1e-10),
        (0, 1e-9),
        (1e-12, 2e-12),
        (0, 3e-300),
        (-1e-11, 1e-11),
    ],
)
def test_values_too_small_for_axis_raise_chart_error(low, high):
    with pytest.raises(ChartError, match="scale the data first") as exc_zero:
        charts.bar([{"k": "a", "v": low}, {"k": "b", "v": high}], "k", "v")
    assert exc_zero.value.beanie_hint
    with pytest.raises(ChartError, match="scale the data first") as exc_data:
        charts.scatter([{"x": 1, "y": low}, {"x": 2, "y": high}], "x", "y")
    assert exc_data.value.beanie_hint


def test_a_tiny_range_next_to_big_numbers_is_an_error_without_a_zero_floor():
    with pytest.raises(ChartError, match="scale the data first") as exc:
        charts.scatter(
            [{"x": 1, "y": 5.0000001}, {"x": 2, "y": 5.0000003}], "x", "y"
        )
    assert exc.value.beanie_hint
    assert _axis_info(5.0000001, 5.0000003, "zero")["min"] == 0


@pytest.mark.parametrize("low,high", [(0, 1e-5), (1e-6, 5e-6), (0, 0.00003)])
def test_small_numbers_with_a_step_of_six_decimals_still_draw(low, high):
    axis = _axis_info(low, high, "zero")
    assert axis["step"] >= 1e-6
    assert len(axis["ticks"]) <= 7
    assert axis["max"] >= high
    assert axis["decimals"] <= 6


@pytest.mark.parametrize(
    "low,high", [(-9, -3), (-100, -50), (-0.5, -0.1), (-720, -100)]
)
def test_a_zero_floor_axis_holds_zero_when_every_number_is_negative(low, high):
    axis = _axis_info(low, high, "zero")
    assert axis["max"] == 0
    assert axis["min"] <= low
    assert 0.0 in axis["ticks"]


def test_a_data_floor_axis_may_stay_below_zero():
    axis = _axis_info(-9, -3, "data")
    assert axis["max"] < 0


@pytest.mark.parametrize(
    "values,decimals",
    [
        ([1, 2, 3], 0),
        ([0.5, 1.5], 1),
        ([0.25, 3.14159], 2),
        ([0.001, 0.002], 3),
        ([0.00012, 0.5], 5),
        ([1e-6, 1e-5], 6),
        ([0, 0.0], 0),
        ([None, 5], 0),
        ([100.0, 0.0031], 4),
    ],
)
def test_value_decimals_never_round_a_number_to_zero(values, decimals):
    rows = [{"k": f"c{i}", "v": v} for i, v in enumerate(values)]
    spec = parse_spec(charts.bar(rows, "k", "v").html())
    assert spec["y"]["fmt"]["d"] == decimals


def test_single_numeric_x_point_is_centered_in_plot():
    chart = charts.line([{"x": 3, "y": 5}], "x", "y")
    spec = parse_spec(chart.html())
    plot = spec["plot"]
    expected_mid = (plot["x0"] + plot["x1"]) / 2
    assert spec["x"]["px"][0] == pytest.approx(expected_mid, abs=0.5)

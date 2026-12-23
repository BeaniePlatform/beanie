"""Feature tests for bar, barh, and histogram charts."""

from __future__ import annotations

import pytest

from beanie import charts
from beanie.exceptions import ChartError
from tests.charts.helpers import (
    HOSTILE_PARAMS,
    assert_no_unescaped_hostile,
    classes,
    parse_spec,
    parse_xml,
)

pytestmark = pytest.mark.feature

SALES = [
    {"region": "North", "q1": 10, "q2": 20, "q3": 5},
    {"region": "South", "q1": 30, "q2": 25, "q3": 15},
    {"region": "East", "q1": 12, "q2": 0, "q3": 8},
]

ROWS_TWO = [{"k": "a", "v": 1}, {"k": "b", "v": 2}]

NEGATIVE = [
    {"k": c, "v": v} for c, v in zip("abcd", [-9, -7, -3, -8], strict=True)
]


def test_bar_draws_one_bar_per_category():
    chart = charts.bar(SALES, "region", "q1", title="Sales")
    root = parse_xml(chart.svg())
    assert len(classes(root, "bc-bar")) == 3
    spec = parse_spec(chart.html())
    assert spec["type"] == "bar"
    assert spec["x"]["labels"] == ["North", "South", "East"]
    assert spec["x"]["kind"] == "category"
    assert spec["y"]["min"] == 0
    assert spec["bars"]["mode"] == "group"


def test_bar_heights_follow_the_values():
    root = parse_xml(charts.bar(SALES, "region", "q1").svg())
    heights = [float(b.get("height")) for b in classes(root, "bc-bar")]
    assert heights[1] > heights[2] > heights[0]
    assert heights[1] / heights[0] == pytest.approx(3.0, rel=0.01)


def test_grouped_bars_sit_side_by_side():
    chart = charts.bar(SALES, "region", ["q1", "q2"])
    root = parse_xml(chart.svg())
    bars = classes(root, "bc-bar")
    assert len(bars) == 6
    first, second = bars[0], bars[3]
    assert first.get("x") != second.get("x")
    assert parse_spec(chart.html())["stack"] == "none"


def test_stacked_bars_share_a_position_and_stack_up():
    chart = charts.bar(SALES, "region", ["q1", "q2"], stack=True)
    root = parse_xml(chart.svg())
    bars = classes(root, "bc-bar")
    lower, upper = bars[0], bars[3]
    assert lower.get("x") == upper.get("x")
    assert float(upper.get("y")) + float(upper.get("height")) == pytest.approx(
        float(lower.get("y")), abs=0.01
    )
    spec = parse_spec(chart.html())
    assert spec["stack"] == "stack"
    assert spec["y"]["max"] >= 55


def test_percent_stack_fills_to_one_hundred():
    chart = charts.bar(SALES, "region", ["q1", "q2", "q3"], stack="percent")
    spec = parse_spec(chart.html())
    assert spec["y"]["min"] == 0
    assert spec["y"]["max"] == 100
    assert spec["y"]["fmt"]["s"] == "%"
    root = parse_xml(chart.svg())
    bars = [b for b in classes(root, "bc-bar") if b.get("data-i") == "1"]
    total = sum(float(b.get("height")) for b in bars)
    plot = spec["plot"]
    assert total == pytest.approx(plot["y1"] - plot["y0"], abs=0.1)


def test_percent_stack_with_a_zero_total_draws_nothing_tall():
    rows = [{"k": "a", "u": 0, "v": 0}, {"k": "b", "u": 1, "v": 1}]
    chart = charts.bar(rows, "k", ["u", "v"], stack="percent")
    root = parse_xml(chart.svg())
    first = [b for b in classes(root, "bc-bar") if b.get("data-i") == "0"]
    assert all(float(b.get("height")) == pytest.approx(0) for b in first)


def test_stack_values_other_than_the_three_are_an_error():
    with pytest.raises(ChartError, match="stack is") as exc:
        charts.bar(SALES, "region", ["q1", "q2"], stack="wide")
    assert exc.value.beanie_hint


def test_stacked_negative_numbers_are_an_error():
    rows = [{"k": "a", "v": -1.0}]
    with pytest.raises(ChartError, match="at or above zero") as exc:
        charts.bar(rows, "k", "v", stack=True)
    assert exc.value.beanie_hint


def test_grouped_negative_numbers_get_room_below_zero():
    rows = [{"k": "a", "v": -5.0}, {"k": "b", "v": 10.0}]
    spec = parse_spec(charts.bar(rows, "k", "v").html())
    assert spec["y"]["min"] < 0


def test_barh_puts_categories_down_the_side():
    chart = charts.barh(SALES, "region", "q1", title="Sales")
    spec = parse_spec(chart.html())
    assert spec["type"] == "barh"
    assert spec["bars"]["horizontal"] is True
    plot = spec["plot"]
    assert all(plot["y0"] < p < plot["y1"] for p in spec["x"]["px"])
    root = parse_xml(chart.svg())
    widths = [float(b.get("width")) for b in classes(root, "bc-bar")]
    assert widths[1] > widths[2] > widths[0]
    assert len(classes(root, "bc-gl")) >= 2


def test_barh_stacked_and_with_a_reference():
    chart = charts.barh(
        SALES, "region", ["q1", "q2"], stack=True, reference=40
    )
    root = parse_xml(chart.svg())
    assert len(classes(root, "bc-bar")) == 6
    ref = classes(root, "bc-ref")[0]
    assert ref.get("data-v") == "40"
    assert "V" in ref.get("d")


def test_bar_with_a_reference_has_a_horizontal_line():
    root = parse_xml(
        charts.bar(SALES, "region", "q1", reference=[15, 22]).svg()
    )
    refs = classes(root, "bc-ref")
    assert [r.get("data-v") for r in refs] == ["15", "22"]
    assert "H" in refs[0].get("d")


@pytest.mark.parametrize("bad", ["x", True, float("inf")])
def test_a_bad_reference_is_an_error(bad):
    with pytest.raises(ChartError, match="reference") as exc:
        charts.bar(SALES, "region", "q1", reference=bad)
    assert exc.value.beanie_hint


def test_reference_beyond_the_data_widens_the_axis():
    spec = parse_spec(charts.bar(SALES, "region", "q1", reference=500).html())
    assert spec["y"]["max"] >= 500


def test_a_color_column_makes_series_and_accent_picks_one():
    rows = [
        {"k": "a", "g": "u", "v": 1},
        {"k": "a", "g": "w", "v": 2},
        {"k": "b", "g": "u", "v": 3},
    ]
    chart = charts.bar(rows, "k", "v", color="g", accent="u")
    spec = parse_spec(chart.html())
    assert [s["role"] for s in spec["series"]] == ["accent", "context"]
    assert spec["series"][1]["values"] == [2.0, None]


def test_a_missing_value_leaves_no_bar():
    rows = [{"k": "a", "v": 1}, {"k": "b", "v": None}]
    root = parse_xml(charts.bar(rows, "k", "v").svg())
    assert len(classes(root, "bc-bar")) == 1


def test_all_missing_is_an_error():
    with pytest.raises(ChartError, match="no numbers") as exc:
        charts.bar([{"k": "a", "v": None}], "k", "v")
    assert exc.value.beanie_hint


def test_too_many_categories_is_an_error():
    rows = [{"k": str(i), "v": 1} for i in range(201)]
    with pytest.raises(ChartError, match="at most 200") as exc:
        charts.bar(rows, "k", "v")
    assert exc.value.beanie_hint


def test_fractional_values_get_decimals():
    rows = [{"k": "a", "v": 0.25}, {"k": "b", "v": 0.5}]
    spec = parse_spec(charts.bar(rows, "k", "v").html())
    assert spec["y"]["fmt"]["d"] == 2
    rows = [{"k": "a", "v": 0.5}, {"k": "b", "v": 1.5}]
    assert parse_spec(charts.bar(rows, "k", "v").html())["y"]["fmt"]["d"] == 1


def test_a_tiny_chart_is_an_error():
    with pytest.raises(ChartError, match="too small") as exc:
        charts.bar(
            SALES,
            "region",
            "q1",
            width=200,
            height=200,
            title="T",
            subtitle="S",
        )
    assert exc.value.beanie_hint


def test_many_categories_thin_the_axis_labels():
    rows = [{"k": f"cat{i}", "v": i} for i in range(60)]
    root = parse_xml(charts.bar(rows, "k", "v", width=600).svg())
    assert len(classes(root, "bc-xt")) < 60


def test_the_table_has_every_value():
    html = charts.bar(SALES, "region", ["q1", "q2"]).html()
    assert "<td>30</td>" in html
    assert '<th scope="row">South</th>' in html


def test_percent_table_values_carry_the_suffix():
    html = charts.bar(SALES, "region", ["q1", "q2"], stack="percent").html()
    assert "<td>54.5%</td>" in html


# -- histogram -----------------------------------------------------------


def test_histogram_bins_cover_the_range():
    rows = [{"v": x} for x in [0, 1, 2, 3, 4, 10]]
    spec = parse_spec(charts.histogram(rows, "v", bins=5).html())
    assert spec["series"][0]["values"] == [2.0, 2.0, 1.0, 0.0, 1.0]
    assert sum(spec["series"][0]["values"]) == 6
    assert spec["x"]["tips"] == [
        "0 to 2",
        "2 to 4",
        "4 to 6",
        "6 to 8",
        "8 to 10",
    ]


def test_histogram_of_one_value_still_bins():
    rows = [{"v": 5}, {"v": 5}, {"v": 5}]
    spec = parse_spec(charts.histogram(rows, "v", bins=3).html())
    assert sum(spec["series"][0]["values"]) == 3
    assert spec["x"]["tips"][0].startswith("5")


@pytest.mark.parametrize("bins", [0, 201, True, 2.5, "3"])
def test_histogram_bins_must_be_a_sane_whole_number(bins):
    with pytest.raises(ChartError, match="bins") as exc:
        charts.histogram([{"v": 1}, {"v": 2}], "v", bins=bins)
    assert exc.value.beanie_hint


def test_histogram_without_numbers_is_an_error():
    with pytest.raises(ChartError, match="no numbers") as exc:
        charts.histogram([{"v": None}], "v", bins=3)
    assert exc.value.beanie_hint


@pytest.mark.parametrize(
    "values,bins,expected_tips",
    [
        ([0, 20], 2, ["0 to 10", "10 to 20"]),
        ([0, 1.0], 2, ["0.00 to 0.50", "0.50 to 1.00"]),
        ([0.1, 0.4], 2, ["0.10 to 0.25", "0.25 to 0.40"]),
        ([0.05, 0.1], 1, ["0.050 to 0.100"]),
    ],
)
def test_histogram_edge_labels_have_just_enough_decimals(
    values, bins, expected_tips
):
    rows = [{"v": v} for v in values]
    spec = parse_spec(charts.histogram(rows, "v", bins=bins).html())
    assert spec["x"]["tips"] == expected_tips


def test_histogram_chart_and_its_alias():
    rows = [{"ms": v} for v in [1, 2, 2, 3, 3, 3, 4, 9]]
    chart = charts.histogram(rows, "ms", bins=4, title="Latency")
    assert charts.hist is charts.histogram
    spec = parse_spec(chart.html())
    assert spec["type"] == "histogram"
    assert spec["series"][0]["values"] == [3.0, 4.0, 0.0, 1.0]
    assert "to" in spec["x"]["tips"][0]
    root = parse_xml(chart.svg())
    bars = classes(root, "bc-bar")
    assert len(bars) == 4
    assert all("data-tip" in b.attrib for b in bars)
    assert classes(root, "bc-xt")


def test_histogram_needs_the_column():
    with pytest.raises(ChartError, match="'zz' is not in the data") as exc:
        charts.histogram([{"a": 1}], "zz")
    assert exc.value.beanie_hint


@pytest.mark.parametrize("hostile", HOSTILE_PARAMS)
def test_hostile_text_stays_text(hostile):
    rows = [{"k": hostile, "g": hostile, "v": 1}, {"k": "b", "g": "z", "v": 2}]
    chart = charts.bar(
        rows, "k", "v", color="g", title=hostile, subtitle=hostile
    )
    assert_no_unescaped_hostile(chart)
    horizontal = charts.barh(rows, "k", "v", color="g")
    assert_no_unescaped_hostile(horizontal)


def _bar_boxes(chart):
    spec = parse_spec(chart.html())
    root = parse_xml(chart.svg())
    return spec, classes(root, "bc-bar")


@pytest.mark.parametrize("function", [charts.bar, charts.barh])
def test_all_negative_bars_keep_zero_on_the_axis_and_stay_in_the_picture(
    function,
):
    chart = function(NEGATIVE, "k", "v")
    spec, bars = _bar_boxes(chart)
    assert spec["y"]["max"] == 0
    assert spec["y"]["min"] <= -9
    plot = spec["plot"]
    for bar in bars:
        x, y = float(bar.get("x")), float(bar.get("y"))
        width, height = float(bar.get("width")), float(bar.get("height"))
        assert plot["x0"] - 1 <= x
        assert x + width <= plot["x1"] + 1
        assert plot["y0"] - 1 <= y
        assert y + height <= plot["y1"] + 1


def test_all_negative_bars_hang_from_the_zero_line():
    spec, bars = _bar_boxes(charts.bar(NEGATIVE, "k", "v"))
    zero = spec["bars"]["base"]
    assert zero == pytest.approx(spec["plot"]["y0"], abs=0.1)
    for bar in bars:
        assert float(bar.get("y")) == pytest.approx(zero, abs=0.1)


def test_a_histogram_with_bins_too_narrow_to_name_is_an_error():
    rows = [{"v": 1.0}, {"v": 1.0 + 1e-10}]
    with pytest.raises(ChartError, match="too close together") as exc:
        charts.histogram(rows, "v", bins=4)
    assert exc.value.beanie_hint


def test_the_same_series_twice_is_an_error():
    with pytest.raises(ChartError, match="twice") as exc_bar:
        charts.bar(ROWS_TWO, "k", ["v", "v"])
    assert exc_bar.value.beanie_hint
    with pytest.raises(ChartError, match="twice") as exc_line:
        charts.line(ROWS_TWO, "k", ["v", "v"])
    assert exc_line.value.beanie_hint


def test_tiny_values_show_their_digits_in_the_table_and_the_spec():
    rows = [{"k": "a", "v": 0.00012}, {"k": "b", "v": 0.00031}]
    chart = charts.bar(rows, "k", "v")
    assert "<td>0.00012</td>" in chart.html()
    assert parse_spec(chart.html())["series"][0]["values"] == [
        0.00012,
        0.00031,
    ]
    assert parse_spec(chart.html())["y"]["fmt"]["d"] >= 5

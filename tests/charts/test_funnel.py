"""Feature tests for funnel charts."""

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

STEPS = [
    {"step": "Visited", "users": 1000},
    {"step": "Signed up", "users": 400},
    {"step": "Paid", "users": 100},
    {"step": "Renewed", "users": 40},
]

LONG_A = "Visited the product page from search"
LONG_B = "Visited the product page from email"


def _bars(chart: charts.Chart):
    """The bars of the figure, with the color variables as written."""
    return classes(parse_xml(chart.html()), "bc-bar")


def test_a_funnel_draws_one_bar_per_step_in_the_order_of_the_data():
    chart = charts.funnel(STEPS, "step", "users", title="Signup funnel")
    found = _bars(chart)
    assert [b.get("data-i") for b in found] == ["0", "1", "2", "3"]
    widths = [float(b.get("width")) for b in found]
    assert widths == sorted(widths, reverse=True)
    assert widths[0] / widths[1] == pytest.approx(2.5, rel=0.01)
    assert widths[0] / widths[3] == pytest.approx(25.0, rel=0.02)
    root = parse_xml(chart.svg())
    assert [e.text for e in classes(root, "bc-title")] == ["Signup funnel"]


def test_the_bars_start_at_the_same_x_and_have_the_same_height():
    found = _bars(charts.funnel(STEPS, "step", "users"))
    assert len({b.get("x") for b in found}) == 1
    assert len({b.get("height") for b in found}) == 1
    ys = [float(b.get("y")) for b in found]
    assert ys == sorted(ys)


def test_step_names_and_values_are_written_next_to_the_bars():
    root = parse_xml(charts.funnel(STEPS, "step", "users").svg())
    names = [e.text for e in classes(root, "bc-fn-name")]
    values = [e.text for e in classes(root, "bc-fn-value")]
    assert names == ["Visited", "Signed up", "Paid", "Renewed"]
    assert values == [
        "1000",
        "400 (40%)",
        "100 (10%)",
        "40 (4%)",
    ]


def test_every_bar_has_a_tooltip_with_the_shares():
    found = _bars(charts.funnel(STEPS, "step", "users"))
    assert found[0].get("data-tip") == "Visited: 1000"
    assert found[1].get("data-tip") == (
        "Signed up: 400, 40% of the first step, 40% of the previous step"
    )
    assert found[3].get("data-tip") == (
        "Renewed: 40, 4% of the first step, 40% of the previous step"
    )


def test_a_first_step_of_zero_has_no_shares():
    rows = [{"step": "a", "n": 0}, {"step": "b", "n": 0}]
    found = _bars(charts.funnel(rows, "step", "n"))
    assert [b.get("data-tip") for b in found] == ["a: 0", "b: 0"]
    assert [float(b.get("width")) for b in found] == [0.0, 0.0]


def test_decimals_follow_the_data():
    rows = [{"step": "a", "n": 10.5}, {"step": "b", "n": 2.25}]
    root = parse_xml(charts.funnel(rows, "step", "n").svg())
    assert [e.text for e in classes(root, "bc-fn-value")] == [
        "10.5",
        "2.25 (21.4%)",
    ]


def test_the_steps_use_one_blue_ramp_from_light_to_dark():
    found = _bars(charts.funnel(STEPS, "step", "users"))
    fills = [b.get("fill") for b in found]
    assert fills[0].startswith("var(--bc-seq-3,")
    assert fills[-1].startswith("var(--bc-seq-7,")
    assert [f.split(",")[0] for f in fills] == sorted(
        f.split(",")[0] for f in fills
    )
    one = _bars(charts.funnel(STEPS[:1], "step", "users"))
    assert one[0].get("fill").startswith("var(--bc-seq-5,")


def test_an_accent_step_is_red_over_gray_steps():
    found = _bars(charts.funnel(STEPS, "step", "users", accent="Paid"))
    fills = [b.get("fill").split(",")[0] for b in found]
    assert fills == [
        "var(--bc-ctx",
        "var(--bc-ctx",
        "var(--bc-accent",
        "var(--bc-ctx",
    ]


def test_an_accent_that_is_not_a_step_names_the_steps():
    with pytest.raises(ChartError, match="Paid") as exc:
        charts.funnel(STEPS, "step", "users", accent="Nope")
    assert exc.value.beanie_hint


def test_the_html_has_the_spec_the_marks_and_the_table():
    chart = charts.funnel(STEPS, "step", "users", title="T")
    markup = chart.html()
    spec = parse_spec(markup)
    assert spec["v"] == 1
    assert spec["type"] == "funnel"
    assert (spec["w"], spec["h"]) == (1000, 540)
    assert 'data-beanie-chart="funnel"' in markup
    assert 'class="bc-hit"' in markup
    assert 'class="bc-tip"' in markup
    assert 'data-act="png"' in markup
    assert "<details" in markup
    assert markup.count("<tr>") == 5


def test_the_static_picture_has_no_script_and_no_hit_area():
    svg = charts.funnel(STEPS, "step", "users").svg()
    assert "<script" not in svg
    assert "bc-hit" not in svg
    parse_xml(svg)


def test_the_table_view_holds_the_same_numbers():
    markup = charts.funnel(STEPS, "step", "users", title="T").html()
    for step in STEPS:
        assert step["step"] in markup
        assert f">{step['users']}<" in markup


def test_a_funnel_takes_a_dict_of_lists():
    chart = charts.funnel({"step": ["a", "b"], "n": [5, 2]}, "step", "n")
    assert len(_bars(chart)) == 2


def test_errors_are_chart_errors_with_the_names():
    cases = [
        (lambda: charts.funnel(STEPS, "nope", "users"), "nope"),
        (lambda: charts.funnel(STEPS, "step", "nope"), "nope"),
        (
            lambda: charts.funnel({"step": [], "users": []}, "step", "users"),
            "no steps",
        ),
        (
            lambda: charts.funnel([{"step": "a", "n": -1}], "step", "n"),
            "at or above zero",
        ),
        (
            lambda: charts.funnel([{"step": "a", "n": None}], "step", "n"),
            "every step",
        ),
        (
            lambda: charts.funnel(
                [{"step": str(i), "n": 10 - i * 0.01} for i in range(21)],
                "step",
                "n",
            ),
            "at most",
        ),
        (
            lambda: charts.funnel(
                STEPS, "step", "users", width=200, height=200
            ),
            "too small",
        ),
        (
            lambda: charts.funnel(STEPS, "step", "users", width=10),
            "width",
        ),
    ]
    for call, pattern in cases:
        with pytest.raises(ChartError, match=pattern) as exc:
            call()
        assert exc.value.beanie_hint


@pytest.mark.parametrize("hostile", HOSTILE_PARAMS)
def test_hostile_text_stays_text(hostile):
    rows = [{"step": hostile, "n": 10}, {"step": "b", "n": 5}]
    chart = charts.funnel(rows, "step", "n", title=hostile, subtitle=hostile)
    assert_no_unescaped_hostile(chart)
    spec = parse_spec(chart.html())
    assert spec["type"] == "funnel"


def test_a_step_after_an_empty_step_has_no_share_of_the_previous_one():
    rows = [
        {"step": "a", "n": 10},
        {"step": "b", "n": 0},
        {"step": "c", "n": 0},
    ]
    found = _bars(charts.funnel(rows, "step", "n"))
    assert found[1].get("data-tip") == (
        "b: 0, 0% of the first step, 0% of the previous step"
    )
    assert found[2].get("data-tip") == "c: 0, 0% of the first step"


def test_an_accent_can_be_the_full_name_of_a_long_step():
    rows = [
        {"step": LONG_A, "n": 10},
        {"step": "Added to cart", "n": 5},
    ]
    found = _bars(charts.funnel(rows, "step", "n", accent=LONG_A))
    assert "accent" in found[0].get("fill")
    assert "ctx" in found[1].get("fill")


def test_two_long_steps_with_one_start_keep_their_own_names():
    rows = [{"step": LONG_A, "n": 10}, {"step": LONG_B, "n": 5}]
    chart = charts.funnel(rows, "step", "n")
    assert parse_spec(chart.html())["x"]["labels"] == [LONG_A, LONG_B]
    table = chart.html()
    assert LONG_A in table
    assert LONG_B in table
    assert [b.get("data-tip").split(":")[0] for b in _bars(chart)] == [
        LONG_A,
        LONG_B,
    ]
    only_one = _bars(charts.funnel(rows, "step", "n", accent=LONG_B))
    assert "ctx" in only_one[0].get("fill")
    assert "accent" in only_one[1].get("fill")


def test_the_name_drawn_beside_a_bar_is_still_cut():
    rows = [{"step": LONG_A, "n": 10}, {"step": "b", "n": 5}]
    root = parse_xml(charts.funnel(rows, "step", "n").svg())
    drawn = [e.text for e in classes(root, "bc-fn-name")]
    assert len(drawn[0]) <= 28
    assert drawn[0].endswith("...")


def test_a_missing_step_name_is_empty_not_the_word_none():
    rows = [{"step": None, "n": 10}, {"step": "b", "n": 5}]
    chart = charts.funnel(rows, "step", "n")
    assert parse_spec(chart.html())["x"]["labels"] == ["", "b"]
    assert "None" not in chart.html()


def test_small_values_keep_their_significant_digits():
    rows = [{"step": "a", "n": 0.004}, {"step": "b", "n": 0.002}]
    chart = charts.funnel(rows, "step", "n")
    root = parse_xml(chart.svg())
    assert [e.text for e in classes(root, "bc-fn-value")] == [
        "0.004",
        "0.002 (50%)",
    ]
    assert [b.get("data-tip") for b in _bars(chart)] == [
        "a: 0.004",
        "b: 0.002, 50% of the first step, 50% of the previous step",
    ]

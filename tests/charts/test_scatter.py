"""Feature tests for scatter and bubble charts."""

from __future__ import annotations

import re
from pathlib import Path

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

ROWS = [
    {"price": 10, "units": 100, "kind": "a", "rev": 1000.0},
    {"price": 20, "units": 80, "kind": "a", "rev": 1600.0},
    {"price": 30, "units": 40, "kind": "b", "rev": 1200.0},
    {"price": 40, "units": 10, "kind": "c", "rev": 400.0},
]

STYLESHEET = Path(charts.__file__).parent / "static" / "beanie-charts.css"


def test_a_scatter_has_one_dot_per_row_with_its_tip():
    chart = charts.scatter(ROWS, "price", "units", title="Demand")
    root = parse_xml(chart.svg())
    dots = classes(root, "bc-dot")
    assert len(dots) == 4
    assert dots[0].get("data-tip") == "units: price 10, units 100"
    spec = parse_spec(chart.html())
    assert spec["type"] == "scatter"
    assert spec["series"][0]["x"] == [10.0, 20.0, 30.0, 40.0]
    assert spec["series"][0]["y"] == [100.0, 80.0, 40.0, 10.0]
    assert spec["y"]["floor"] == "data"
    assert classes(root, "bc-yt")
    assert classes(root, "bc-xt")


def test_dots_follow_the_numbers():
    root = parse_xml(charts.scatter(ROWS, "price", "units").svg())
    dots = classes(root, "bc-dot")
    xs = [float(d.get("cx")) for d in dots]
    ys = [float(d.get("cy")) for d in dots]
    assert xs == sorted(xs)
    assert ys[0] < ys[-1]


def test_color_makes_groups_with_a_legend():
    chart = charts.scatter(ROWS, "price", "units", color="kind")
    spec = parse_spec(chart.html())
    assert [s["name"] for s in spec["series"]] == ["a", "b", "c"]
    assert [s["color"] for s in spec["series"]] == ["s1", "s2", "s3"]
    assert len(classes(parse_xml(chart.svg()), "bc-lg")) == 3


def test_more_than_three_groups_is_an_error():
    rows = [{"x": i, "y": i, "g": str(i)} for i in range(4)]
    with pytest.raises(ChartError, match="at most 3 groups") as exc:
        charts.scatter(rows, "x", "y", color="g")
    assert exc.value.beanie_hint


def test_bubbles_grow_with_the_size_column():
    chart = charts.scatter(ROWS, "price", "units", size="rev")
    spec = parse_spec(chart.html())
    assert spec["type"] == "bubble"
    assert spec["series"][0]["size"] == [1000.0, 1600.0, 1200.0, 400.0]
    radii = [
        float(d.get("r")) for d in classes(parse_xml(chart.svg()), "bc-dot")
    ]
    assert radii[1] == max(radii)
    assert radii[3] == min(radii)
    assert "rev 1600" in classes(parse_xml(chart.svg()), "bc-dot")[1].get(
        "data-tip"
    )


def test_bubbles_of_one_size_get_the_largest_radius():
    rows = [{"x": 1, "y": 1, "s": 5}, {"x": 2, "y": 2, "s": 5}]
    root = parse_xml(charts.scatter(rows, "x", "y", size="s").svg())
    assert {d.get("r") for d in classes(root, "bc-dot")} == {"18"}


def test_a_negative_size_is_an_error():
    with pytest.raises(ChartError, match="at or above zero") as exc:
        charts.scatter([{"x": 1, "y": 1, "s": -1}], "x", "y", size="s")
    assert exc.value.beanie_hint


def test_rows_with_a_gap_are_left_out():
    rows = [
        {"x": 1, "y": 1},
        {"x": None, "y": 2},
        {"x": 3, "y": None},
        {"x": 4, "y": 4},
    ]
    root = parse_xml(charts.scatter(rows, "x", "y").svg())
    assert len(classes(root, "bc-dot")) == 2


def test_no_points_is_an_error():
    with pytest.raises(ChartError, match="no numbers") as exc:
        charts.scatter([{"x": None, "y": 1}], "x", "y")
    assert exc.value.beanie_hint


def test_too_many_points_is_an_error():
    rows = [{"x": i, "y": i} for i in range(2001)]
    with pytest.raises(ChartError, match="at most 2000") as exc:
        charts.scatter(rows, "x", "y")
    assert exc.value.beanie_hint


def test_a_missing_column_is_named():
    with pytest.raises(ChartError, match="'nope' is not in the data") as exc:
        charts.scatter(ROWS, "price", "nope")
    assert exc.value.beanie_hint


def test_a_tiny_chart_is_an_error():
    with pytest.raises(ChartError, match="too small") as exc:
        charts.scatter(
            ROWS, "price", "units", color="kind", width=200, height=200
        )
    assert exc.value.beanie_hint


def test_the_table_and_the_note():
    html = charts.scatter(ROWS, "price", "units", size="rev").html()
    assert '<th scope="col">rev</th>' in html
    assert "<td>1600</td>" in html
    assert "Scale follows the visible points" in html
    plain = charts.scatter(ROWS, "price", "units").html()
    assert '<th scope="col">rev</th>' not in plain


@pytest.mark.parametrize("hostile", HOSTILE_PARAMS)
def test_hostile_text_stays_text(hostile):
    rows = [{"x": 1, "y": 1, "g": hostile}, {"x": 2, "y": 3, "g": "z"}]
    chart = charts.scatter(rows, "x", "y", color="g", title=hostile)
    assert_no_unescaped_hostile(chart)


def test_marks_stay_inside_the_plot_even_on_the_axis_edge():
    chart = charts.scatter(ROWS, "price", "units", size="rev")
    spec = parse_spec(chart.html())
    plot = spec["plot"]
    assert spec["pad"] >= 18
    for dot in classes(parse_xml(chart.svg()), "bc-dot"):
        cx, cy, r = (float(dot.get(k)) for k in ("cx", "cy", "r"))
        assert plot["x0"] <= cx - r + 1
        assert cx + r - 1 <= plot["x1"]
        assert plot["y0"] <= cy - r + 1
        assert cy + r - 1 <= plot["y1"]


def test_the_area_of_a_bubble_follows_the_size():
    rows = [{"x": i, "y": i, "s": s} for i, s in enumerate([1, 4, 9, 100])]
    root = parse_xml(charts.scatter(rows, "x", "y", size="s").svg())
    radii = [float(d.get("r")) for d in classes(root, "bc-dot")]
    areas = [r * r for r in radii]
    assert areas[1] / areas[2] == pytest.approx(4 / 9, rel=0.01)
    assert areas[2] / areas[3] == pytest.approx(9 / 100, rel=0.01)
    assert radii[3] == max(radii)
    assert min(radii) >= 2.0


def test_a_bubble_of_size_zero_is_still_drawn():
    rows = [{"x": 1, "y": 1, "s": 0}, {"x": 2, "y": 2, "s": 5}]
    root = parse_xml(charts.scatter(rows, "x", "y", size="s").svg())
    assert float(classes(root, "bc-dot")[0].get("r")) == pytest.approx(2.0)


def test_bubbles_of_size_zero_only_get_the_least_radius():
    rows = [{"x": 1, "y": 1, "s": 0}, {"x": 2, "y": 2, "s": 0}]
    root = parse_xml(charts.scatter(rows, "x", "y", size="s").svg())
    assert {d.get("r") for d in classes(root, "bc-dot")} == {"2"}


def test_the_stylesheet_hides_a_dot_unless_it_is_kept_or_hot():
    css = " ".join(STYLESHEET.read_text(encoding="utf-8").split())
    assert re.search(r"\.bc-dot \{[^}]*opacity: 0;", css)
    assert ".bc-dot[data-keep], .bc-dot.bc-hot { opacity: 1; }" in css


@pytest.mark.parametrize(
    "chart",
    [
        charts.scatter(ROWS, "price", "units"),
        charts.scatter(ROWS, "price", "units", color="kind"),
        charts.scatter(ROWS, "price", "units", size="rev"),
        charts.scatter(ROWS, "price", "units", color="kind", size="rev"),
    ],
    ids=["scatter", "scatter-groups", "bubble", "bubble-groups"],
)
def test_every_point_of_a_scatter_or_bubble_stays_drawn_with_the_stylesheet(
    chart,
):
    dots = classes(parse_xml(chart.svg()), "bc-dot")
    assert len(dots) == len(ROWS)
    assert all(dot.get("data-keep") == "" for dot in dots)
    in_page = classes(parse_xml(chart.svg("auto")), "bc-dot")
    assert all(dot.get("data-keep") == "" for dot in in_page)

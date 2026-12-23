"""Feature tests for automatic and explicit point_size dot radii across charts."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from beanie import charts
from beanie.exceptions import BeanieError, ChartError
from tests.charts.helpers import classes, parse_spec, parse_xml
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

STYLESHEET = Path(charts.__file__).parent / "static" / "beanie-charts.css"


def _hover_growth() -> float:
    css = " ".join(STYLESHEET.read_text(encoding="utf-8").split())
    match = re.search(
        r"\.bc-dot\.bc-hot\s*\{[^}]*transform:\s*scale\(([0-9.]+)\);", css
    )
    assert match, "no .bc-dot.bc-hot scale rule in stylesheet"
    return float(match.group(1))


def _rows(count: int):
    return [
        {"x": i % 97, "y": (i * 31) % 89, "g": "a" if i % 2 else "b"}
        for i in range(count)
    ]


def _radii(chart: charts.Chart) -> set[float]:
    return {
        float(dot.attrib["r"])
        for dot in classes(parse_xml(chart.svg()), "bc-dot")
    }


def test_a_scatter_of_five_points_has_maximum_automatic_radius():
    assert _radii(charts.scatter(_rows(5), "x", "y")) == pytest.approx([8.0])


def test_a_scatter_of_two_thousand_points_keeps_minimum_automatic_radius():
    assert _radii(charts.scatter(_rows(2000), "x", "y")) == pytest.approx(
        [4.0]
    )


def test_a_scatter_of_five_hundred_points_is_in_between():
    (radius,) = _radii(charts.scatter(_rows(500), "x", "y"))
    assert 4.0 < radius < 8.0


def test_scatter_radius_never_grows_as_point_count_increases():
    counts = [5, 50, 200, 500, 1000, 2000]
    radii = [
        next(iter(_radii(charts.scatter(_rows(n), "x", "y")))) for n in counts
    ]
    assert radii == sorted(radii, reverse=True)
    assert max(radii) == pytest.approx(8.0)
    assert min(radii) == pytest.approx(4.0)


def test_the_groups_of_a_scatter_share_one_radius():
    chart = charts.scatter(_rows(60), "x", "y", color="g")
    assert _radii(chart) == pytest.approx([8.0])


def test_a_small_scatter_chart_gets_smaller_dots_than_the_default_size():
    default = _radii(charts.scatter(_rows(300), "x", "y"))
    small = _radii(charts.scatter(_rows(300), "x", "y", width=420, height=300))
    assert max(small) < min(default)


def test_bubbles_are_not_changed_by_the_density():
    rows = [{"x": i, "y": i, "s": s} for i, s in enumerate([1, 4, 9, 100])]
    few = _radii(charts.scatter(rows, "x", "y", size="s"))
    many = [{"x": i, "y": i, "s": 100} for i in range(400)] + rows
    crowded = _radii(charts.scatter(many, "x", "y", size="s"))
    assert max(few) == pytest.approx(18.0)
    assert min(few) == pytest.approx(2.0)
    assert max(crowded) == pytest.approx(18.0)


def test_a_grown_dot_stays_inside_the_plot_on_the_edge_of_an_axis():
    growth = _hover_growth()
    chart = charts.scatter(_rows(5), "x", "y")
    spec = parse_spec(chart.html())
    plot = spec["plot"]
    assert spec["pad"] >= 8.0 * growth
    for dot in classes(parse_xml(chart.svg()), "bc-dot"):
        cx, cy, r = (float(dot.attrib[k]) for k in ("cx", "cy", "r"))
        grown = r * growth
        assert plot["x0"] <= cx - grown + 1
        assert cx + grown - 1 <= plot["x1"]
        assert plot["y0"] <= cy - grown + 1
        assert cy + grown - 1 <= plot["y1"]


def _days(count: int):
    return [{"day": i, "v": float(i % 7)} for i in range(count)]


@pytest.mark.parametrize("build", [charts.line, charts.area])
def test_the_dots_of_a_line_or_an_area_follow_the_room_per_point(build):
    few = _radii(build(_days(12), "day", "v"))
    mid = _radii(build(_days(60), "day", "v"))
    many = _radii(build(_days(120), "day", "v"))
    assert few == pytest.approx([6.0])
    assert 3.0 < next(iter(mid)) < 6.0
    assert many == pytest.approx([3.0])


def test_the_dots_of_multiples_follow_the_room_per_point_of_a_panel():
    rows = [
        {"day": d, "v": float(d % 5), "who": who}
        for who in "ab"
        for d in range(6)
    ]
    assert _radii(
        charts.multiples(rows, "day", "v", by="who")
    ) == pytest.approx([5.0])
    crowded = [
        {"day": d, "v": float(d % 5), "who": who}
        for who in "abcdef"
        for d in range(120)
    ]
    assert _radii(
        charts.multiples(crowded, "day", "v", by="who")
    ) == pytest.approx([2.5])


# -- point_size ----------------------------------------------------------


def _build(name: str, rows_count: int = 12, **kwargs):
    if name == "scatter":
        return charts.scatter(_rows(rows_count), "x", "y", **kwargs)
    if name == "multiples":
        rows = [
            {"day": d, "v": float(d % 5), "who": who}
            for who in "ab"
            for d in range(rows_count)
        ]
        return charts.multiples(rows, "day", "v", by="who", **kwargs)
    return getattr(charts, name)(_days(rows_count), "day", "v", **kwargs)


BUILDERS = ["scatter", "line", "area", "multiples"]


@pytest.mark.parametrize("name", BUILDERS)
@pytest.mark.parametrize("count", [12, 120])
def test_point_size_sets_the_radius_whatever_the_number_of_points(name, count):
    assert _radii(_build(name, count, point_size=6)) == pytest.approx([6.0])


def test_point_size_holds_for_two_thousand_scatter_points():
    chart = charts.scatter(_rows(2000), "x", "y", point_size=7.5)
    assert _radii(chart) == pytest.approx([7.5])


@pytest.mark.parametrize("name", BUILDERS)
def test_no_point_size_is_the_automatic_size(name):
    assert _build(name).svg() == _build(name, point_size=None).svg()


BAD = [
    0,
    -1,
    0.0,
    True,
    False,
    "6",
    float("nan"),
    float("inf"),
    21,
    [],
    1e9,
    10**400,
]


@pytest.mark.parametrize("name", BUILDERS)
@pytest.mark.parametrize("bad", BAD, ids=repr)
def test_a_wrong_point_size_is_a_chart_error_that_names_the_argument(
    name, bad
):
    with pytest.raises(ChartError) as caught:
        _build(name, point_size=bad)
    assert "point_size" in str(caught.value)
    assert caught.value.beanie_hint
    assert isinstance(caught.value, BeanieError)


def test_a_bubble_has_no_point_size():
    rows = [{"x": i, "y": i, "s": i + 1} for i in range(4)]
    with pytest.raises(ChartError) as caught:
        charts.scatter(rows, "x", "y", size="s", point_size=4)
    assert "point_size" in str(caught.value)
    assert "bubble" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("name", BUILDERS)
def test_the_four_functions_take_the_same_parameter(name):
    parameter = inspect.signature(getattr(charts, name)).parameters[
        "point_size"
    ]
    assert parameter.default is None
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.annotation in (float | None, "float | None")


def test_a_big_point_size_keeps_the_grown_dot_inside_the_plot():
    growth = _hover_growth()
    chart = charts.scatter(_rows(5), "x", "y", point_size=20)
    spec = parse_spec(chart.html())
    plot = spec["plot"]
    assert spec["pad"] >= 20 * growth
    for dot in classes(parse_xml(chart.svg()), "bc-dot"):
        cx, cy = float(dot.attrib["cx"]), float(dot.attrib["cy"])
        grown = 20 * growth
        assert plot["x0"] <= cx - grown + 1
        assert cx + grown - 1 <= plot["x1"]
        assert plot["y0"] <= cy - grown + 1
        assert cy + grown - 1 <= plot["y1"]


def test_the_docs_page_explains_point_size_with_an_example():
    page = REPOSITORY / "docs" / "frame" / "charts.md"
    text = page.read_text(encoding="utf-8")
    assert "point_size=" in text
    assert "`point_size`" in text

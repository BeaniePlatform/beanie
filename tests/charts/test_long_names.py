"""Chart texts that look like color variables, and long names that differ late.

A static export must show the text of the data as it is, and two different
names must stay two groups, categories, panels or cells even when their first
characters are equal.
"""

from __future__ import annotations

import pytest

from beanie import charts
from beanie.exceptions import ChartError
from tests.charts.helpers import parse_spec

pytestmark = pytest.mark.unit

TOKEN_TEXT = "var(--bc-nope,#fff)"
KNOWN_TEXT = "use var(--bc-ink,#000) here"
FIRST = "A" * 60 + "1"
SECOND = "A" * 60 + "2"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_category_that_looks_like_a_color_variable_exports_as_text(
    theme: str,
) -> None:
    chart = charts.bar(
        [{"x": TOKEN_TEXT, "y": 1}, {"x": "b", "y": 2}], "x", "y"
    )
    assert TOKEN_TEXT in chart.svg(theme)


def test_the_repr_of_a_chart_keeps_a_text_that_looks_like_a_variable() -> None:
    chart = charts.bar(
        [{"x": TOKEN_TEXT, "y": 1}, {"x": "b", "y": 2}], "x", "y"
    )
    assert TOKEN_TEXT in chart._repr_svg_()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_title_with_a_known_variable_keeps_its_own_text(theme: str) -> None:
    chart = charts.bar(
        [{"x": "a", "y": 1}, {"x": "b", "y": 2}],
        "x",
        "y",
        title=KNOWN_TEXT,
    )
    assert KNOWN_TEXT in chart.svg(theme)


def _groups() -> list[dict[str, object]]:
    return [
        {"x": number, "y": number, "g": name}
        for number in (1, 2)
        for name in (FIRST, SECOND)
    ]


def test_line_groups_that_differ_after_the_sixtieth_character_stay_two() -> (
    None
):
    chart = charts.line(_groups(), "x", "y", color="g")
    assert len(parse_spec(chart.html())["series"]) == 2


def test_scatter_groups_that_differ_after_the_sixtieth_character_stay_two() -> (
    None
):
    rows = [
        {"x": 1, "y": 1, "g": FIRST},
        {"x": 2, "y": 2, "g": SECOND},
    ]
    chart = charts.scatter(rows, "x", "y", color="g")
    assert len(parse_spec(chart.html())["series"]) == 2


def test_bar_categories_that_differ_after_the_120th_character_stay_two() -> (
    None
):
    rows = [
        {"x": "C" * 120 + "1", "y": 1},
        {"x": "C" * 120 + "2", "y": 2},
    ]
    spec = parse_spec(charts.bar(rows, "x", "y").html())
    assert spec["series"][0]["values"] == [1.0, 2.0]
    assert len(spec["x"]["labels"]) == 2


@pytest.mark.parametrize("cut", [60, 120])
def test_heatmap_cells_that_differ_after_the_cut_stay_two(cut: int) -> None:
    rows = [
        {"x": "A" * cut + "1", "y": "k", "v": 1},
        {"x": "A" * cut + "2", "y": "k", "v": 2},
    ]
    cells = parse_spec(charts.heatmap(rows, "x", "y", "v").html())["cells"]
    assert len(cells["cols"]) == 2
    assert cells["values"] == [[1.0, 2.0]]


def test_panels_that_differ_after_the_cut_stay_two() -> None:
    chart = charts.multiples(_groups(), "x", "y", "g")
    panels = parse_spec(chart.html())["panels"]
    assert len(panels) == 2
    assert [panel["series"][0]["values"] for panel in panels] == [
        [1.0, 2.0],
        [1.0, 2.0],
    ]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_series_name_that_looks_like_a_color_variable_exports_as_text(
    theme: str,
) -> None:
    rows = [{"x": 1, "a": 1, "b": 2}, {"x": 2, "a": 2, "b": 1}]
    chart = charts.line(rows, "x", ["a", "b"])
    named = charts.line(
        [{"x": 1, TOKEN_TEXT: 1, "b": 2}, {"x": 2, TOKEN_TEXT: 2, "b": 1}],
        "x",
        [TOKEN_TEXT, "b"],
    )
    assert chart.svg(theme)
    assert TOKEN_TEXT in named.svg(theme)


def test_a_title_with_an_unknown_variable_exports_as_text() -> None:
    title = "see var(--bc-zzz,#000)"
    chart = charts.bar(
        [{"x": "a", "y": 1}, {"x": "b", "y": 2}], "x", "y", title=title
    )
    assert title in chart.svg("light")


HUGE = "H" * 1_000_000


def test_a_huge_panel_name_keeps_the_output_small() -> None:
    rows = [
        {"x": 1, "y": 1, "g": HUGE + "1"},
        {"x": 1, "y": 1, "g": HUGE + "2"},
    ]
    markup = charts.multiples(rows, "x", "y", "g").html()
    assert len(markup) < 100_000
    assert len(parse_spec(markup)["panels"]) == 2


def test_a_huge_heatmap_name_keeps_the_output_small() -> None:
    rows = [
        {"x": HUGE + "1", "y": HUGE + "a", "v": 1},
        {"x": HUGE + "2", "y": HUGE + "b", "v": 2},
    ]
    markup = charts.heatmap(rows, "x", "y", "v").html()
    assert len(markup) < 100_000
    assert len(parse_spec(markup)["cells"]["cols"]) == 2


def test_the_error_for_two_equal_group_names_prints_a_short_name() -> None:
    mixed = [
        {"x": 1, "y": 1, "g": "1" * 4000},
        {"x": 2, "y": 2, "g": int("1" * 4000)},
    ]
    with pytest.raises(ChartError) as caught:
        charts.line(mixed, "x", "y", color="g")
    assert len(str(caught.value)) < 1_000

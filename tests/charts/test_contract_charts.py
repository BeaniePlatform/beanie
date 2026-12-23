"""The markup contract of the charts (spec version 1), for every type."""

from __future__ import annotations

import pytest

from beanie import charts
from tests.charts.helpers import classes, every_chart, parse_spec, parse_xml

pytestmark = pytest.mark.contract

AXIS_TYPES = ["line", "area", "bar", "barh", "histogram", "scatter", "bubble"]
NOTE = {
    "line": "Scale follows the visible lines",
    "area": "Scale follows the visible lines",
    "bar": "Scale follows the visible bars",
    "barh": "Scale follows the visible bars",
    "histogram": "Scale follows the visible bars",
    "scatter": "Scale follows the visible points",
    "bubble": "Scale follows the visible points",
}
CHARTS = every_chart()


def _root_of(name: str):
    html = CHARTS[name].html()
    start = html.index("<svg")
    end = html.index("</svg>") + len("</svg>")
    return parse_xml(html[start:end])


@pytest.mark.parametrize("name", AXIS_TYPES)
def test_a_value_axis_type_has_the_templates_the_script_clones(name):
    root = _root_of(name)
    assert classes(root, "bc-gl")
    assert classes(root, "bc-yt")
    assert classes(root, "bc-yaxis")
    first = classes(root, "bc-gl")[0]
    for attribute in ("d", "stroke", "stroke-width"):
        assert first.get(attribute)
    label = classes(root, "bc-yt")[0]
    for attribute in ("x", "y", "font-size", "fill"):
        assert label.get(attribute)


@pytest.mark.parametrize("name", AXIS_TYPES)
def test_the_note_is_hidden_with_its_fixed_phrase(name):
    notes = classes(_root_of(name), "bc-note")
    assert len(notes) == 1
    assert notes[0].get("hidden") == ""
    assert notes[0].text == NOTE[name]


@pytest.mark.parametrize("name", list(CHARTS))
def test_every_type_has_one_hit_area_and_an_inert_spec(name):
    root = _root_of(name)
    hits = classes(root, "bc-hit")
    assert len(hits) == 1
    assert hits[0].get("tabindex") == "0"
    spec = parse_spec(CHARTS[name].html())
    assert spec["v"] == 1
    assert spec["type"] == name
    assert spec["w"] == CHARTS[name].width


@pytest.mark.parametrize("name", list(CHARTS))
def test_nothing_in_the_picture_runs_or_loads(name):
    markup = CHARTS[name].svg()
    for banned in ("<script", "foreignObject", "style=", "href=", "onload"):
        assert banned not in markup, banned
    html = CHARTS[name].html()
    assert html.count("<script") == 1  # only the inert spec


@pytest.mark.parametrize("name", list(CHARTS))
def test_text_carries_its_look_as_attributes(name):
    root = _root_of(name)
    for text in root.iter("{http://www.w3.org/2000/svg}text"):
        for attribute in ("font-size", "font-weight", "fill"):
            assert text.get(attribute), (name, text.text, attribute)


@pytest.mark.parametrize("name", ["area", "bar", "scatter"])
def test_multi_series_groups_and_legend_entries_match(name):
    root = _root_of(name)
    groups = {g.get("data-s") for g in classes(root, "bc-s")}
    entries = {e.get("data-s") for e in classes(root, "bc-lg")}
    assert len(groups) >= 2
    assert entries == groups
    for entry in classes(root, "bc-lg"):
        assert entry.get("role") == "button"
        assert entry.get("tabindex") == "0"
        assert entry.get("aria-pressed") == "true"


@pytest.mark.parametrize("name", ["line", "barh"])
def test_single_series_charts_omit_legend_entries(name):
    root = _root_of(name)
    groups = {g.get("data-s") for g in classes(root, "bc-s")}
    entries = classes(root, "bc-lg")
    assert len(groups) == 1
    assert not entries


def test_multiples_value_axis_groups_carry_panel_index_and_single_charts_do_not():
    panel_rows = [
        {"day": d, "v": d + idx, "who": who}
        for idx, who in enumerate(("a", "b"))
        for d in (1, 2, 3)
    ]
    multi = parse_xml(charts.multiples(panel_rows, "day", "v", by="who").svg())
    assert [g.get("data-p") for g in classes(multi, "bc-grid")] == ["0", "1"]
    assert [g.get("data-p") for g in classes(multi, "bc-yaxis")] == ["0", "1"]

    single = _root_of("bar")
    assert all(g.get("data-p") is None for g in classes(single, "bc-grid"))
    assert all(g.get("data-p") is None for g in classes(single, "bc-yaxis"))


def test_theme_tables_are_immutable_against_process_global_mutation() -> None:
    from typing import Any

    from beanie.charts import _parts, _tokens

    themes: Any = _tokens.THEMES
    light_theme: Any = _tokens.THEMES["light"]
    dark_theme: Any = _tokens.THEMES["dark"]
    parts_light: Any = _parts.LIGHT

    with pytest.raises(TypeError):
        themes["light"] = {}
    with pytest.raises(TypeError):
        light_theme["accent"] = "#000000"
    with pytest.raises(TypeError):
        dark_theme["surface"] = "#000000"
    with pytest.raises(TypeError):
        parts_light["accent"] = "#000000"

    svg = charts.line([{"x": 1, "y": 2}, {"x": 2, "y": 4}], "x", "y").svg()
    assert "#0e7c70" in svg

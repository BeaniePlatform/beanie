"""Unit tests for SVG/HTML markup escaping, truncation, control-char stripping, and spec JSON safety."""

from __future__ import annotations

import json
import re

import pytest

from beanie import charts
from tests.charts.helpers import (
    HOSTILE_PARAMS,
    classes,
    parse_spec,
    parse_xml,
    raw_spec,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("value", HOSTILE_PARAMS)
def test_hostile_text_in_title_and_labels_is_escaped_and_well_formed(value):
    rows = [{"k": value, "v": 1}, {"k": "ok", "v": 2}]
    chart = charts.bar(rows, "k", "v", title=value, subtitle=value)
    svg = chart.svg()
    root = parse_xml(svg)
    title_el = classes(root, "bc-title")[0]
    assert title_el.text is not None
    assert len(title_el.text) <= 120
    assert "<script>alert" not in svg
    assert "onerror=1>" not in svg


def test_long_title_and_series_name_are_cut_with_three_dots():
    long_title = "a" * 200
    long_series = "s" * 100
    rows = [{"k": "x", long_series: 5}]
    chart = charts.bar(rows, "k", long_series, title=long_title)
    root = parse_xml(chart.svg())
    title_text = classes(root, "bc-title")[0].text
    assert title_text == ("a" * 117) + "..."
    spec = parse_spec(chart.html())
    assert spec["series"][0]["name"] == ("s" * 57) + "..."


def test_control_characters_and_line_separators_are_removed_while_tabs_stay():
    raw_title = "a\x00b\x1fc\x7fd\u2028e\u2029f"
    tab_title = "tab\there"
    chart = charts.bar([{"k": "x", "v": 1}], "k", "v", title=raw_title)
    root = parse_xml(chart.svg())
    assert classes(root, "bc-title")[0].text == "abcdef"
    chart_tab = charts.bar([{"k": "x", "v": 1}], "k", "v", title=tab_title)
    root_tab = parse_xml(chart_tab.svg())
    assert classes(root_tab, "bc-title")[0].text == "tab\there"


@pytest.mark.parametrize("code", [0xFFFE, 0xFFFF, 0xD800, 0xDFFF])
def test_characters_xml_forbids_are_dropped(code):
    bad = "a" + chr(code) + "b"
    chart = charts.bar([{"k": bad, "v": 1}], "k", "v", title=bad)
    root = parse_xml(chart.svg())
    assert classes(root, "bc-title")[0].text == "ab"
    assert parse_spec(chart.html())["x"]["labels"] == ["ab"]


def test_spec_json_escapes_what_could_end_the_script_block():
    tricky_label = "</script><b>&"
    sep_label = "a\u2028b\u2029c"
    rows = [{"k": tricky_label, "v": 1}, {"k": sep_label, "v": 2}]
    html = charts.bar(rows, "k", "v").html()
    raw = raw_spec(html)
    for char in ("<", ">", "&", "\u2028", "\u2029"):
        assert char not in raw
    parsed = json.loads(raw)
    assert parsed["x"]["labels"][0] == tricky_label
    assert parsed["x"]["labels"][1] == "abc"


def test_chart_id_uses_stable_eight_hex_char_hash():
    c1 = charts.bar([{"k": "a", "v": 1}], "k", "v")
    c2 = charts.bar([{"k": "a", "v": 1}], "k", "v")
    c3 = charts.bar([{"k": "a", "v": 2}], "k", "v")
    assert c1.id == c2.id
    assert c1.id != c3.id
    assert re.fullmatch(r"bc-[0-9a-f]{8}", c1.id)

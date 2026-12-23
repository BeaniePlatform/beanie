"""Shared pure helpers for chart tests (no models, no fixtures)."""

from __future__ import annotations

import json
import os
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from beanie import charts
from tests.support.requirements import unmet

HOSTILE = [
    "<script>alert(1)</script>",
    '"><img src=x onerror=1>',
    "' onload='x",
    "</script><script>",
    "javascript:alert(1)",
    "a&b<c>d\"e'f",
    "\u202eright-to-left\u200bzero width",
    "x" * 100_000,
]

HOSTILE_PARAMS = [
    pytest.param(value, id=f"hostile{number}")
    for number, value in enumerate(HOSTILE)
]


def raw_spec(markup: str) -> str:
    """The raw JSON text of the first inert spec block in `html()` output."""
    match = re.search(
        r'<script type="application/json" class="bc-spec">(.*?)</script>',
        markup,
        re.S,
    )
    assert match, "no spec block"
    return match.group(1)


def parse_spec(markup: str) -> dict[str, Any]:
    """The parsed spec dict of the first inert block in `html()` output."""
    return json.loads(raw_spec(markup))


def parse_xml(markup: str) -> ET.Element:
    return ET.fromstring(markup)


def classes(root: ET.Element, name: str) -> list[ET.Element]:
    """All elements of a tree that have the css class `name`."""
    return [
        element
        for element in root.iter()
        if name in (element.get("class") or "").split()
    ]


def every_chart() -> dict[str, charts.Chart]:
    """One chart instance of each chart type supported by beanie.charts."""
    rows = [
        {"k": "a", "g": "u", "v": 3.0, "w": 5.0},
        {"k": "b", "g": "u", "v": 5.0, "w": 2.0},
        {"k": "c", "g": "v", "v": 4.0, "w": 7.0},
        {"k": "a", "g": "v", "v": 6.0, "w": 1.0},
    ]
    flat = [r for r in rows if r["g"] == "u"]
    return {
        "line": charts.line(flat, "k", "v", title="t"),
        "area": charts.area(rows[:3], "k", ["v", "w"], stack=True),
        "bar": charts.bar(flat, "k", ["v", "w"]),
        "barh": charts.barh(flat, "k", "v", stack="percent"),
        "histogram": charts.histogram(rows, "v", bins=3),
        "scatter": charts.scatter(rows, "v", "w", color="g"),
        "bubble": charts.scatter(rows, "v", "w", size="v"),
        "heatmap": charts.heatmap(rows, "k", "g", "v"),
    }


def css_variables(block: str) -> dict[str, str]:
    """Extract `--bc-<name>: <value>;` declarations from a CSS block."""
    return dict(re.findall(r"--bc-([a-z0-9-]+):\s*([^;]+);", block))


def auto_theme_vars(
    chart: charts.Chart,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return `(light_vars, dark_vars)` emitted by `chart.svg(theme='auto')`."""
    markup = chart.svg(theme="auto", id="theme-probe")
    match = re.search(r"<style>(.*?)</style>", markup, re.S)
    assert match, "no style block in auto theme svg"
    style = match.group(1)
    media_pos = style.index("@media")
    return css_variables(style[:media_pos]), css_variables(style[media_pos:])


def assert_no_unescaped_hostile(chart: charts.Chart) -> None:
    """Assert hostile payloads stay escaped in both `svg()` and `html()`."""
    svg = chart.svg()
    figure = chart.html()
    inert = re.sub(r"<script.*?</script>", "", figure, flags=re.S)
    for markup in (svg, inert):
        assert "<script>alert" not in markup
        assert "<img" not in markup.replace("&lt;img", "")
        assert "onerror=1>" not in markup
        assert " onload=" not in markup.replace("&#x27; onload=", "")
    assert figure.count("<script") == 1
    assert figure.count("</script>") == 1
    parse_xml(svg)
    parse_spec(figure)


def require_jsdom(*, need_c8: bool = False) -> tuple[str, Path]:
    """Return `(node_bin, c8_bin)` or skip/fail via `BEANIE_REQUIRE_JSDOM`."""
    node = shutil.which("node")
    js_dir = Path(__file__).parent / "js"
    c8 = (
        js_dir
        / "node_modules"
        / ".bin"
        / ("c8.cmd" if os.name == "nt" else "c8")
    )
    jsdom_ok = (js_dir / "node_modules" / "jsdom").is_dir()
    if node is None or not jsdom_ok or (need_c8 and not c8.exists()):
        unmet(
            "BEANIE_REQUIRE_JSDOM",
            "needs Node and the packages of tests/charts/js (npm ci there)",
            "Node or a package is missing: run npm ci in tests/charts/js",
        )
    return node, c8

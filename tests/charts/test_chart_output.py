"""Unit tests for Chart output formats: svg(), html(), png(), save(), and ids."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from beanie import charts
from beanie.exceptions import ChartError
from tests.charts.helpers import HOSTILE_PARAMS, classes, parse_xml

pytestmark = pytest.mark.unit

ROWS = [{"k": "a", "v": 1}, {"k": "b", "v": 3}]


def _make(**kwargs):
    return charts.bar(ROWS, "k", "v", title="Same", **kwargs)


# -- ids --------------------------------------------------------------


def test_equal_charts_get_equal_default_ids():
    assert _make().html() == _make().html()
    assert _make().id == _make().id


def test_two_equal_charts_on_one_page_take_their_own_ids():
    first = _make().html(id="first")
    second = _make().html(id="second")
    assert 'id="first"' in first
    assert 'aria-labelledby="first-t first-d"' in first
    assert 'aria-labelledby="second-t second-d"' in second
    for markup, mine, other in (
        (first, "first", "second"),
        (second, "second", "first"),
    ):
        assert f'id="{mine}-t"' in markup
        assert other not in markup
        ids = re.findall(r'\bid="([^"]+)"', markup)
        assert all(i.startswith(mine) for i in ids), ids
        assert len(ids) == len(set(ids))
    assert _make().id not in first


def test_the_svg_takes_an_id_too_and_the_clip_path_follows():
    markup = _make().svg(id="mine")
    assert 'id="mine-t"' in markup
    assert 'id="mine-c"' in markup
    assert 'clip-path="url(#mine-c)"' in markup
    assert _make().id not in markup


@pytest.mark.parametrize("theme", ["light", "dark", "auto"])
def test_svg_emits_id_attribute_on_root_element_for_all_themes(theme: str):
    chart = _make()
    custom = chart.svg(theme=theme, id="rev-chart")
    root = parse_xml(custom)
    assert root.attrib.get("id") == "rev-chart"
    assert custom.count('id="rev-chart"') == 1
    assert 'id="rev-chart-t"' in custom
    assert 'id="rev-chart-d"' in custom
    assert chart.id not in custom

    default = chart.svg(theme=theme)
    default_root = parse_xml(default)
    assert default_root.attrib.get("id") == chart.id
    assert default.count(f'id="{chart.id}"') == 1


def test_html_keeps_id_on_figure_without_duplicating_on_svg():
    markup = _make().html(id="rev-chart")
    assert markup.count('id="rev-chart"') == 1
    svg_start = markup.index("<svg")
    svg_tag = markup[svg_start : markup.index(">", svg_start) + 1]
    assert 'id="' not in svg_tag


@pytest.mark.parametrize(
    "bad", ["", "1abc", "a b", 'a"b', "a" * 65, "<x>", 5, "ü"]
)
def test_a_bad_id_is_an_error(bad):
    with pytest.raises(ChartError, match="id is letters") as exc_html:
        _make().html(id=bad)
    assert exc_html.value.beanie_hint
    with pytest.raises(ChartError, match="id is letters") as exc_svg:
        _make().svg(id=bad)
    assert exc_svg.value.beanie_hint


# -- html options, save, and repr -------------------------------------


def test_html_export_false_omits_export_buttons():
    with_export = _make().html(export=True)
    without_export = _make().html(export=False)
    assert 'class="bc-tools"' in with_export
    assert 'class="bc-tools"' not in without_export


@pytest.mark.parametrize("bad", [1, 0, "yes", None])
def test_non_bool_export_is_an_error(bad):
    with pytest.raises(ChartError, match="export is True or False") as exc:
        _make().html(export=bad)
    assert exc.value.beanie_hint


def test_repr_svg_returns_light_svg():
    chart = _make()
    assert chart._repr_svg_() == chart.svg("light")


def test_save_writes_svg_and_rejects_unknown_suffix(tmp_path: Path):
    chart = _make()
    svg_file = tmp_path / "out.svg"
    chart.save(svg_file)
    assert svg_file.read_text(encoding="utf-8") == chart.svg("light")
    with pytest.raises(
        ChartError, match=r"save\(\) writes \.svg or \.png"
    ) as exc:
        chart.save(tmp_path / "out.jpg")
    assert exc.value.beanie_hint


def test_save_writes_png(tmp_path: Path):
    pytest.importorskip("resvg_py")
    chart = _make()
    png_file = tmp_path / "out.png"
    chart.save(png_file, theme="dark", scale=1.0)
    assert png_file.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


# -- the scale and theme of a PNG -------------------------------------


@pytest.mark.parametrize("bad_theme", ["auto", "blue", 123])
def test_a_png_rejects_themes_other_than_light_and_dark(bad_theme):
    with pytest.raises(
        ChartError, match="a PNG needs the theme 'light' or 'dark'"
    ) as exc:
        _make().png(theme=bad_theme)
    assert exc.value.beanie_hint


@pytest.mark.parametrize(
    "scale", [0, -1, 0.1, 4.5, 1e9, float("nan"), True, "2"]
)
def test_a_png_scale_outside_the_range_is_an_error(scale):
    pytest.importorskip("resvg_py")
    with pytest.raises(
        ChartError, match=r"scale is a number from 0.5 to 4.0"
    ) as exc:
        _make().png(scale=scale)
    assert exc.value.beanie_hint


def test_a_png_that_would_be_too_big_is_an_error():
    pytest.importorskip("resvg_py")
    big = charts.bar(ROWS, "k", "v", width=4000, height=4000)
    with pytest.raises(ChartError, match="million pixels") as exc:
        big.png(scale=2.0)
    assert exc.value.beanie_hint
    assert big.png(scale=1.0)[:4] == b"\x89PNG"


def test_the_ends_of_the_scale_work():
    pytest.importorskip("resvg_py")
    assert _make().png(scale=0.5)[:4] == b"\x89PNG"
    assert _make().png(scale=4)[:4] == b"\x89PNG"


# -- script-only elements stay only when we wrote them ----------------


@pytest.mark.parametrize("hostile", HOSTILE_PARAMS)
def test_hostile_text_cannot_remove_or_keep_script_elements(hostile):
    sneaky = '<line class="bc-cross" x1="0"/><rect class="bc-hit"/>'
    rows = [{"k": sneaky + hostile, "v": 1}, {"k": "b", "v": 2}]
    chart = charts.bar(rows, "k", "v", title=sneaky, subtitle=sneaky)
    svg = chart.svg()
    root = parse_xml(svg)
    assert not classes(root, "bc-cross")
    assert not classes(root, "bc-hit")
    assert not classes(root, "bc-note")
    assert (
        "&lt;line class=&quot;bc-cross&quot;" in svg or "bc-cross" not in svg
    )
    assert len(classes(root, "bc-bar")) == 2
    assert "bc-cross" in "".join(root.itertext())


# -- the auto theme ---------------------------------------------------


def test_the_auto_theme_has_a_style_and_says_where_it_is_for():
    markup = _make().svg(theme="auto")
    assert markup.count("<style>") == 1
    assert "prefers-color-scheme: dark" in markup
    assert "style-src" in charts.Chart.svg.__doc__
    assert "<style" not in _make().svg()
    assert "<style" not in _make().html()


def test_the_auto_style_is_for_its_own_picture_only():
    markup = _make().svg(theme="auto", id="first")
    style = markup[markup.index("<style>") :]
    assert "svg{" not in style
    assert "#first{" in style
    assert markup.count('id="first"') == 1
    parse_xml(markup)
    other = _make().svg(theme="auto", id="second")
    assert "#second{" in other
    assert "#first" not in other


def test_an_unknown_theme_is_an_error():
    with pytest.raises(ChartError, match="theme must be") as exc:
        _make().svg(theme="blue")
    assert exc.value.beanie_hint


@pytest.mark.parametrize("label", ["a\ufffeb", "a\uffffb", "a\ud800b"])
def test_a_label_xml_forbids_still_gives_well_formed_svg(label):
    rows = [{"k": label, "v": 1}, {"k": "b", "v": 2}]
    chart = charts.bar(rows, "k", "v", title=label)
    markup = chart.svg()
    parse_xml(markup)
    markup.encode("utf-8")
    chart.html().encode("utf-8")
    assert chart.id


def test_seven_series_give_a_long_table_with_gaps_left_out():
    names = [f"s{i}" for i in range(7)]
    rows = [
        {
            "k": k,
            **{
                n: (None if (n, k) == ("s6", "b") else i + j)
                for j, n in enumerate(names)
            },
        }
        for i, k in enumerate("abc")
    ]
    html = charts.area(rows, "k", names, stack="percent").html()
    table = html[html.index("<table") :]
    assert table[: table.index("</thead>")].count('<th scope="col">') == 3
    assert table.count("<tr>") == 1 + (7 * 3 - 1)
    assert "%</td>" in table
    wide = charts.line(rows, "k", names[:6]).html()
    assert wide[wide.index("<table") :].count('<th scope="col">') == 7

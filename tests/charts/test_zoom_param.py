"""Unit tests for the zoom HTML parameter and output flags."""

from __future__ import annotations

from pathlib import Path

import pytest

from beanie import charts
from beanie.exceptions import ChartError

pytestmark = pytest.mark.unit

ROWS = [{"k": "a", "v": 1}, {"k": "b", "v": 3}, {"k": "c", "v": 2}]


def _make() -> charts.Chart:
    return charts.bar(ROWS, "k", "v", title="Zoom")


def test_zoom_is_on_by_default_and_marks_nothing():
    assert "data-zoom" not in _make().html()
    assert _make().html() == _make().html(zoom=True)


def test_zoom_false_marks_the_figure_for_the_script():
    html = _make().html(zoom=False)
    assert 'data-zoom="off"' in html
    assert html.count("data-zoom") == 1


def test_zoom_false_changes_only_that_attribute():
    on = _make().html()
    off = _make().html(zoom=False)
    assert off.replace(' data-zoom="off"', "") == on


def test_zoom_works_with_export_off_and_a_given_id():
    html = _make().html(export=False, id="mine", zoom=False)
    assert 'id="mine"' in html
    assert "bc-tools" not in html
    assert 'data-zoom="off"' in html


@pytest.mark.parametrize("value", [None, 0, 1, "no", "off", [], 1.0])
def test_zoom_takes_only_true_or_false(value):
    with pytest.raises(ChartError, match="zoom") as exc:
        _make().html(zoom=value)
    assert exc.value.beanie_hint


def test_the_svg_has_no_zoom_parameter_and_no_attribute():
    assert "data-zoom" not in _make().svg()
    with pytest.raises(TypeError):
        _make().svg(zoom=False)


@pytest.mark.parametrize("flag", ["export", "zoom"])
@pytest.mark.parametrize("value", ["no", 0, None, 1])
def test_the_flags_of_html_are_checked_alike(flag, value):
    with pytest.raises(ChartError, match=f"{flag} is True or False") as exc:
        _make().html(**{flag: value})
    assert exc.value.beanie_hint


@pytest.mark.parametrize("call", ["svg", "png"])
def test_a_theme_that_is_not_a_text_is_a_chart_error(call):
    """Unhashable theme values such as a list must raise ChartError, not TypeError."""
    with pytest.raises(ChartError, match="theme") as exc:
        getattr(_make(), call)(theme=[])
    assert exc.value.beanie_hint


def test_save_takes_the_scale_of_a_png(tmp_path: Path):
    pytest.importorskip("resvg_py")
    small = tmp_path / "small.png"
    big = tmp_path / "big.png"
    _make().save(small, scale=1)
    _make().save(big, scale=3)

    def size(path: Path) -> tuple[int, int]:
        raw = path.read_bytes()
        return int.from_bytes(raw[16:20]), int.from_bytes(raw[20:24])

    one, three = size(small), size(big)
    assert three[0] == one[0] * 3
    assert three[1] == one[1] * 3

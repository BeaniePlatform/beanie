"""Charts negative validation, limits, extreme numerics, and missing-extra scenarios
(FC-43, FC-55, FC-58, FC-63, FC-64)."""

from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from beanie import charts
from beanie.exceptions import ChartError

pytestmark = pytest.mark.scenario


@pytest.mark.parametrize("builder", [charts.bar, charts.line])
@pytest.mark.parametrize(
    "bad_value, expected_fragment",
    [
        (True, "a chart needs numbers"),
        ("10", "a chart needs numbers"),
        (float("inf"), "holds an infinity"),
        (Decimal("sNaN"), "a chart needs numbers"),
        (1e16, "scale the data first"),
        (1e-7, "scale the data first"),
    ],
)
def test_invalid_numeric_values_raise_chart_error_with_hint(
    builder: Any, bad_value: Any, expected_fragment: str
):
    """FC-43: Invalid numerics raise ChartError with specific message and beanie_hint."""
    rows = [{"x": "a", "y": bad_value}, {"x": "b", "y": 2.0}]
    with pytest.raises(ChartError) as caught:
        builder(rows, x="x", y="y")
    assert expected_fragment in str(caught.value)
    assert caught.value.beanie_hint


def test_chart_limits_and_limit_plus_one_errors():
    """FC-55: Exact chart limits succeed and limit + 1 raises ChartError with hint."""
    # 1. 8 vs 9 y series
    row_8 = {"x": "a", **{f"s{i}": float(i + 1) for i in range(8)}}
    assert (
        "<svg"
        in charts.line([row_8], x="x", y=[f"s{i}" for i in range(8)]).svg()
    )
    row_9 = {**row_8, "s8": 9.0}
    with pytest.raises(ChartError) as caught:
        charts.line([row_9], x="x", y=[f"s{i}" for i in range(9)])
    assert caught.value.beanie_hint

    # 2. 10 color= groups fold smallest into "Other", plus collision when top group is "Other"
    color_rows = [
        {"x": "a", "g": f"g{i}", "y": float(100 - i)} for i in range(10)
    ]
    folded_svg = charts.bar(color_rows, x="x", y="y", color="g").svg()
    assert "Other" in folded_svg

    colliding_rows = [
        {"x": "a", "g": "Other" if i == 0 else f"g{i}", "y": float(100 - i)}
        for i in range(10)
    ]
    with pytest.raises(ChartError) as caught:
        charts.bar(colliding_rows, x="x", y="y", color="g")
    assert caught.value.beanie_hint

    # 3. 2000 vs 2001 points
    pts_2000 = [{"x": i, "y": float(i)} for i in range(2000)]
    assert "<svg" in charts.line(pts_2000, x="x", y="y").svg()
    pts_2001 = [*pts_2000, {"x": 2000, "y": 2000.0}]
    with pytest.raises(ChartError) as caught:
        charts.line(pts_2001, x="x", y="y")
    assert caught.value.beanie_hint

    # 4. 200 vs 201 bars
    bars_200 = [{"x": f"c{i}", "y": 1.0} for i in range(200)]
    assert "<svg" in charts.bar(bars_200, x="x", y="y").svg()
    bars_201 = [*bars_200, {"x": "c200", "y": 1.0}]
    with pytest.raises(ChartError) as caught:
        charts.bar(bars_201, x="x", y="y")
    assert caught.value.beanie_hint

    # 5. 5000 vs 5001 heatmap cells (100 x 50 = 5000; 101 x 50 = 5050 > 5000)
    hm_5000 = [
        {"x": f"x{i}", "y": f"y{j}", "v": float(i + j)}
        for i in range(100)
        for j in range(50)
    ]
    assert "<svg" in charts.heatmap(hm_5000, x="x", y="y", value="v").svg()
    hm_over = [*hm_5000, {"x": "x100", "y": "y0", "v": 1.0}]
    with pytest.raises(ChartError) as caught:
        charts.heatmap(hm_over, x="x", y="y", value="v")
    assert caught.value.beanie_hint

    # 6. 20 vs 21 funnel steps
    funnel_20 = [{"x": f"step{i}", "y": float(100 - i)} for i in range(20)]
    assert "<svg" in charts.funnel(funnel_20, x="x", y="y").svg()
    funnel_21 = [*funnel_20, {"x": "step20", "y": 1.0}]
    with pytest.raises(ChartError) as caught:
        charts.funnel(funnel_21, x="x", y="y")
    assert caught.value.beanie_hint

    # 7. 36 vs 37 multiples panels (height=750)
    mult_36 = [
        {"x": x, "y": float(x + p), "p": f"p{p}"}
        for p in range(36)
        for x in (1, 2)
    ]
    assert (
        "<svg"
        in charts.multiples(mult_36, x="x", y="y", by="p", height=750).svg()
    )
    mult_37 = [
        *mult_36,
        {"x": 1, "y": 1.0, "p": "p36"},
        {"x": 2, "y": 2.0, "p": "p36"},
    ]
    with pytest.raises(ChartError) as caught:
        charts.multiples(mult_37, x="x", y="y", by="p", height=750)
    assert caught.value.beanie_hint

    # 8. 3 vs 4 scatter groups
    scat_3 = [{"x": i, "y": float(i), "g": f"g{i}"} for i in range(3)]
    assert "<svg" in charts.scatter(scat_3, x="x", y="y", color="g").svg()
    scat_4 = [*scat_3, {"x": 3, "y": 3.0, "g": "g3"}]
    with pytest.raises(ChartError) as caught:
        charts.scatter(scat_4, x="x", y="y", color="g")
    assert caught.value.beanie_hint


def test_extreme_numeric_bounds_small_decimals_negatives_and_single_point():
    """FC-58: 1e-6/0/1e15 bounds, 0.004 precision, all-negative baseline 0, single x-point."""
    # Exact bounds succeed (1e-6 with a step >= 1e-6, 0, and 1e15)
    bound_rows = [
        {"k": "tiny", "v": 1e-6},
        {"k": "zero", "v": 0.0},
        {"k": "scale", "v": 1e-5},
    ]
    assert ET.fromstring(
        charts.bar(bound_rows, x="k", y="v").svg()
    ).tag.endswith("svg")
    huge_rows = [{"k": "huge", "v": 1e15}, {"k": "zero", "v": 0.0}]
    assert ET.fromstring(
        charts.bar(huge_rows, x="k", y="v").svg()
    ).tag.endswith("svg")

    # Small decimal 0.004 is never rounded to 0 in HTML table / tooltips
    small_rows = [{"k": "a", "v": 0.004}, {"k": "b", "v": 0.008}]
    small_html = charts.bar(small_rows, x="k", y="v").html(id="small")
    assert "0.004" in small_html
    funnel_html = charts.funnel(small_rows, x="k", y="v").html(id="fsmall")
    assert "0.004" in funnel_html

    # All-negative bars and areas keep 0 on the value axis
    neg_rows = [
        {"k": "a", "v": -10.0},
        {"k": "b", "v": -25.0},
        {"k": "c", "v": -5.0},
    ]
    neg_bar_svg = charts.bar(neg_rows, x="k", y="v").svg()
    assert ">0<" in neg_bar_svg
    neg_area_svg = charts.area(
        [{"x": 1, "v": -10.0}, {"x": 2, "v": -25.0}, {"x": 3, "v": -5.0}],
        x="x",
        y="v",
    ).svg()
    assert ">0<" in neg_area_svg

    # Single-point numeric x-axis centers cleanly in the plot
    single_chart = charts.line([{"x": 42, "y": 7}], x="x", y="y")
    root = ET.fromstring(single_chart.svg())
    assert root.tag.endswith("svg")
    assert "42" in single_chart.html(id="single")


def test_invalid_chart_structure_and_output_options_raise_chart_error(
    tmp_path: Path,
):
    """FC-63: Empty rows, missing column, color collision, duplicate y, bad stack/options/suffix."""
    valid_rows = [{"k": "a", "v": 10.0}, {"k": "b", "v": 20.0}]
    valid_chart: Any = charts.bar(valid_rows, x="k", y="v")
    bar_any: Any = charts.bar

    cases: list[tuple[Any, str]] = [
        (lambda: charts.bar([], x="k", y="v"), "k"),
        (lambda: charts.bar({"k": [], "v": []}, x="k", y="v"), "no "),
        (lambda: charts.bar(valid_rows, x="k", y="missing"), "missing"),
        (
            lambda: charts.bar(
                [{"k": "a", "g": 1, "v": 1.0}, {"k": "a", "g": "1", "v": 2.0}],
                x="k",
                y="v",
                color="g",
            ),
            "1",
        ),
        (
            lambda: charts.bar(valid_rows, x="k", y=["v", "v"]),
            "same column twice",
        ),
        (
            lambda: bar_any(
                [{"k": "a", "v": 1.0, "w": 2.0}],
                x="k",
                y=["v", "w"],
                stack="bad",
            ),
            "stack",
        ),
        (lambda: valid_chart.html(zoom="yes"), "zoom"),
        (lambda: valid_chart.html(export=1), "export"),
        (lambda: valid_chart.svg(theme=123), "theme"),
        (lambda: valid_chart.save(tmp_path / "x.jpg"), ".jpg"),
    ]
    for call, expected in cases:
        with pytest.raises(ChartError) as caught:
            call()
        assert expected.lower() in str(caught.value).lower()
        assert caught.value.beanie_hint


_MISSING_RESVG_SCRIPT = """
import json
import sys
from pathlib import Path

sys.modules["resvg_py"] = None

from beanie import charts
from beanie.exceptions import BeanieError, ChartError, ChartExtraError, MissingDependencyError

out_png = Path(sys.argv[1])
chart = charts.bar([{"k": "a", "v": 10.0}, {"k": "b", "v": 20.0}], x="k", y="v")

result = {
    "svg_ok": chart.svg().startswith("<svg"),
    "html_ok": '<figure class="bc"' in chart.html(),
}

for label, fn in [("png", chart.png), ("save_png", lambda: chart.save(out_png))]:
    try:
        fn()
    except Exception as error:
        result[label] = {
            "type": type(error).__name__,
            "is_chart_extra": isinstance(error, ChartExtraError),
            "is_chart_error": isinstance(error, ChartError),
            "is_beanie_error": isinstance(error, BeanieError),
            "is_missing_dep": isinstance(error, MissingDependencyError),
            "is_import_error": isinstance(error, ImportError),
            "message": str(error),
            "hint": getattr(error, "beanie_hint", ""),
        }

print(json.dumps(result))
"""


def test_missing_resvg_raises_chart_extra_error_while_svg_and_html_succeed(
    tmp_path: Path,
):
    """FC-64: Without resvg_py, png() and save(.png) raise ChartExtraError; svg()/html() work."""
    out_png = tmp_path / "out.png"
    proc = subprocess.run(
        [sys.executable, "-c", _MISSING_RESVG_SCRIPT, str(out_png)],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["svg_ok"] is True
    assert payload["html_ok"] is True

    for label in ("png", "save_png"):
        info = payload[label]
        assert info["type"] == "ChartExtraError"
        assert info["is_chart_extra"] is True
        assert info["is_chart_error"] is True
        assert info["is_beanie_error"] is True
        assert info["is_missing_dep"] is True
        assert info["is_import_error"] is True
        assert "beanie[charts]" in info["hint"]
    assert not out_png.exists()

"""Unit tests for line and area charts (including stacked and percent areas)."""

from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET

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

pytestmark = pytest.mark.unit


@pytest.fixture
def days() -> list[dt.date]:
    start = dt.date(2025, 10, 12)
    return [start + dt.timedelta(days=i) for i in range(10)]


@pytest.fixture
def rows(days: list[dt.date]) -> list[dict[str, object]]:
    return [
        {"day": day, "revenue": 100.0 + 10 * i, "orders": 5 + i}
        for i, day in enumerate(days)
    ]


def _ref_ys(chart: charts.Chart) -> dict[float, float]:
    root = parse_xml(chart.svg())
    ys: dict[float, float] = {}
    for path in classes(root, "bc-ref"):
        found = re.match(r"M[-0-9.]+ ([-0-9.]+)H", path.get("d") or "")
        assert found is not None
        ys[float(path.get("data-v") or "0")] = float(found.group(1))
    return ys


# -- basic SVG, legend, and HTML structure ----------------------------


def test_a_line_chart_is_a_well_formed_svg(rows):
    chart = charts.line(
        rows, "day", ["revenue", "orders"], title="Daily", subtitle="Invented"
    )
    root = parse_xml(chart.svg())
    assert root.get("viewBox") == "0 0 1000 540"
    assert root.get("role") == "img"
    assert len(classes(root, "bc-line")) == 2
    assert [e.text for e in classes(root, "bc-title")] == ["Daily"]
    assert [e.text for e in classes(root, "bc-subtitle")] == ["Invented"]


def test_two_series_get_a_legend_and_one_series_does_not(rows):
    two = parse_xml(charts.line(rows, "day", ["revenue", "orders"]).svg())
    one = parse_xml(charts.line(rows, "day", "revenue").svg())
    assert [e.text for e in classes(two, "bc-lg-name")] == [
        "revenue",
        "orders",
    ]
    assert classes(one, "bc-lg") == []
    for entry in classes(two, "bc-lg"):
        assert entry.get("role") == "button"
        assert entry.get("aria-pressed") == "true"
        assert entry.get("tabindex") == "0"


def test_the_legend_wraps_into_rows(rows):
    names = [f"a long series name number {n}" for n in range(8)]
    wide = [
        {"day": r["day"], **{n: float(i) for i, n in enumerate(names)}}
        for r in rows
    ]
    chart = charts.line(wide, "day", names)
    root = parse_xml(chart.svg())
    ys = {e.get("y") for e in classes(root, "bc-lg-name")}
    assert len(ys) > 1


def test_html_has_the_figure_the_spec_and_the_table(rows):
    chart = charts.line(rows, "day", ["revenue", "orders"], title="Daily")
    markup = chart.html()
    assert markup.startswith(
        f'<figure class="bc" data-beanie-chart="line" id="{chart.id}"'
    )
    spec = parse_spec(markup)
    assert spec["v"] == 1
    assert spec["type"] == "line"
    assert spec["w"] == 1000
    assert spec["h"] == 540
    assert [s["name"] for s in spec["series"]] == ["revenue", "orders"]
    assert len(spec["x"]["px"]) == len(spec["x"]["labels"]) == 10
    assert spec["x"]["labels"][0] == "12 Oct"
    assert spec["x"]["tips"][0] == "Sun 12 Oct 2025"
    assert spec["y"]["floor"] == "zero"
    assert spec["y"]["min"] == 0
    assert spec["y"]["max"] >= 190
    assert spec["plot"]["x0"] < spec["plot"]["x1"]
    assert (
        'class="bc-tip" role="status" aria-live="polite" hidden=""' in markup
    )
    assert 'class="bc-tools" hidden=""' in markup
    assert markup.count("<tr>") == 11
    assert "<caption>Daily</caption>" in markup
    assert "<details" in markup
    assert "<summary>Table</summary>" in markup


def test_the_id_is_stable_and_follows_the_content(rows):
    first = charts.line(rows, "day", "revenue")
    assert first.id == charts.line(rows, "day", "revenue").id
    assert first.id != charts.line(rows, "day", "orders").id
    assert first.id in first.html()


def test_the_static_svg_has_no_script_and_no_script_only_parts(rows):
    svg = charts.line(rows, "day", "revenue").svg()
    for word in (
        "<script",
        "onclick",
        "bc-hit",
        "bc-cross",
        "bc-note",
        "hidden",
    ):
        assert word not in svg


def test_html_keeps_the_script_only_parts(rows):
    markup = charts.line(rows, "day", "revenue").html()
    for name in ("bc-hit", "bc-cross", "bc-note"):
        assert name in markup
    assert "Scale follows the visible lines" in markup


def test_themes_write_the_colors_or_a_style(rows):
    chart = charts.line(rows, "day", ["revenue", "orders"], accent="orders")
    light = chart.svg("light")
    dark = chart.svg("dark")
    auto = chart.svg("auto")
    assert "var(" not in light
    assert "var(" not in dark
    assert "#0e7c70" in light
    assert "#3fc1b0" in dark
    assert "#ffffff" in light
    assert "#1c1818" in dark
    assert "var(--bc-accent" in auto
    assert "prefers-color-scheme: dark" in auto
    parse_xml(auto)


def test_html_uses_variables_with_the_light_fallback(rows):
    markup = charts.line(rows, "day", "revenue").html()
    assert "var(--bc-ink,#0b0b0b)" in markup
    assert "var(--bc-surface,#ffffff)" in markup
    assert "<style" not in markup
    assert 'style="' not in markup


# -- roles, accent, palette, and color grouping -----------------------


def test_accent_and_context_roles(rows):
    spec = parse_spec(
        charts.line(rows, "day", ["revenue", "orders"], accent="orders").html()
    )
    assert [(s["color"], s["role"]) for s in spec["series"]] == [
        ("ctx", "context"),
        ("accent", "accent"),
    ]
    assert spec["series"][1].get("end") is True
    assert "end" not in spec["series"][0]


def test_a_single_series_is_the_accent(rows):
    spec = parse_spec(charts.line(rows, "day", "revenue").html())
    assert spec["series"][0]["color"] == "accent"


def test_many_series_take_the_palette_in_order(rows):
    spec = parse_spec(charts.line(rows, "day", ["revenue", "orders"]).html())
    assert [s["color"] for s in spec["series"]] == ["s1", "s2"]


def test_an_unknown_accent_is_an_error(rows):
    with pytest.raises(
        ChartError, match=r"accent 'nope'.*revenue, orders"
    ) as exc:
        charts.line(rows, "day", ["revenue", "orders"], accent="nope")
    assert exc.value.beanie_hint


def test_more_than_eight_columns_are_an_error(rows):
    names = [f"c{n}" for n in range(9)]
    data = [{"day": r["day"], **{n: 1.0 for n in names}} for r in rows]
    with pytest.raises(ChartError, match="at most 8 series") as exc:
        charts.line(data, "day", names)
    assert exc.value.beanie_hint


def test_color_splits_into_series_and_folds_after_eight(days):
    data = [
        {"day": day, "group": f"g{g}", "v": float(g + 1)}
        for day in days
        for g in range(12)
    ]
    spec = parse_spec(charts.line(data, "day", "v", color="group").html())
    names = [s["name"] for s in spec["series"]]
    assert len(names) == 8
    assert names[-1] == "Other"
    assert spec["series"][-1]["color"] == "other"
    totals = sorted((g + 1 for g in range(12)), reverse=True)
    other = sum(totals[7:])
    assert spec["series"][-1]["values"][0] == other


def test_color_with_a_list_of_y_is_an_error(rows):
    with pytest.raises(ChartError, match="one column name") as exc:
        charts.line(rows, "day", ["revenue", "orders"], color="day")
    assert exc.value.beanie_hint


def test_color_series_are_aligned_on_the_union_of_x(days):
    data = [
        {"day": days[0], "g": "a", "v": 1.0},
        {"day": days[1], "g": "a", "v": 2.0},
        {"day": days[1], "g": "b", "v": 5.0},
        {"day": days[2], "g": "b", "v": 6.0},
    ]
    spec = parse_spec(charts.line(data, "day", "v", color="g").html())
    assert spec["series"][0]["values"] == [1.0, 2.0, None]
    assert spec["series"][1]["values"] == [None, 5.0, 6.0]


def test_the_folded_series_adds_what_exists(days):
    data = []
    for g in range(10):
        for i, day in enumerate(days[:3]):
            value = None if (g <= 1 and i == 1) else float(g + 1)
            data.append({"day": day, "g": f"g{g}", "v": value})
    spec = parse_spec(charts.line(data, "day", "v", color="g").html())
    other = spec["series"][-1]
    assert other["name"] == "Other"
    assert other["values"] == [6.0, 3.0, 6.0]


@pytest.mark.parametrize("pair", [(None, ""), (1, "1")])
def test_two_groups_with_one_text_are_not_one_series(pair):
    """Distinct group keys that format to the same label must not merge."""
    data = [
        {"day": 1, "n": 1, "g": pair[0]},
        {"day": 2, "n": 2, "g": pair[0]},
        {"day": 1, "n": 3, "g": pair[1]},
        {"day": 2, "n": 4, "g": pair[1]},
    ]
    with pytest.raises(ChartError, match="same name") as raised:
        charts.line(data, "day", "n", color="g")
    assert raised.value.beanie_hint


def test_equal_groups_of_different_number_types_are_one_series():
    """A numpy number equal to a Python number is the same group."""
    numpy = pytest.importorskip("numpy")
    data = [
        {"day": 1, "n": 1, "g": 1},
        {"day": 2, "n": 2, "g": numpy.int64(1)},
        {"day": 1, "n": 3, "g": 1.5},
        {"day": 2, "n": 4, "g": numpy.float64(1.5)},
    ]
    spec = parse_spec(charts.line(data, "day", "n", color="g").html())
    assert [s["name"] for s in spec["series"]] == ["1", "1.5"]


# -- gaps, limits, validation, axes, and labels -----------------------


def test_a_gap_starts_a_new_run_of_the_path(days):
    data = [
        {"day": d, "v": v}
        for d, v in zip(
            days, [1, 2, None, 4, 5, None, None, 8, 9, 10], strict=True
        )
    ]
    root = parse_xml(charts.line(data, "day", "v").svg())
    path = classes(root, "bc-line")[0].get("d")
    assert path is not None
    assert path.count("M") == 3
    assert len(classes(root, "bc-dot")) == 7


def test_x_must_not_repeat_inside_a_series(days):
    data = [{"day": days[0], "v": 1.0}, {"day": days[0], "v": 2.0}]
    with pytest.raises(ChartError, match="same x value twice") as exc:
        charts.line(data, "day", "v")
    assert exc.value.beanie_hint


def test_no_numbers_is_an_error(days):
    with pytest.raises(ChartError, match="no numbers") as exc:
        charts.line([{"day": d, "v": None} for d in days], "day", "v")
    assert exc.value.beanie_hint


def test_too_many_points_is_an_error():
    data = [{"i": i, "v": 1.0} for i in range(2001)]
    with pytest.raises(ChartError, match="at most 2000 points") as exc:
        charts.line(data, "i", "v")
    assert exc.value.beanie_hint


def test_many_points_have_no_dots():
    data = [{"i": i, "v": float(i % 7)} for i in range(500)]
    root = parse_xml(charts.line(data, "i", "v").svg())
    assert classes(root, "bc-dot") == []
    assert len(classes(root, "bc-line")) == 1


def test_a_missing_column_names_the_column(rows):
    with pytest.raises(ChartError, match="'zzz'") as exc_y:
        charts.line(rows, "day", "zzz")
    assert exc_y.value.beanie_hint
    with pytest.raises(ChartError, match="'nope'") as exc_x:
        charts.line(rows, "nope", "revenue")
    assert exc_x.value.beanie_hint


def test_y_needs_a_column(rows):
    with pytest.raises(ChartError, match="at least one column") as exc:
        charts.line(rows, "day", [])
    assert exc.value.beanie_hint


@pytest.mark.parametrize(
    "width,height,pattern",
    [
        (100, 540, "width must be from 200 to 4000 pixels"),
        (1000, 5000, "height must be from 200 to 4000 pixels"),
        ("1000", 540, "width must be a whole number of pixels"),
        (True, 540, "width must be a whole number of pixels"),
    ],
)
def test_a_bad_size_is_an_error(rows, width, height, pattern):
    with pytest.raises(ChartError, match=pattern) as exc:
        charts.line(rows, "day", "revenue", width=width, height=height)
    assert exc.value.beanie_hint


def test_a_tiny_chart_is_an_error(rows):
    with pytest.raises(ChartError, match="too small") as exc:
        charts.line(
            rows,
            "day",
            ["revenue", "orders"],
            title="t",
            subtitle="s",
            width=200,
            height=200,
        )
    assert exc.value.beanie_hint


def test_negative_values_use_a_data_floor(days):
    data = [
        {"day": d, "v": v}
        for d, v in zip(
            days, [-30, -10, 0, 20, 40, 90, 50, 10, -20, -5], strict=True
        )
    ]
    spec = parse_spec(charts.line(data, "day", "v").html())
    assert spec["y"]["floor"] == "data"
    assert spec["y"]["min"] < 0


def test_number_and_category_axes():
    numbers = [{"n": i * 2.5, "v": float(i)} for i in range(6)]
    spec = parse_spec(charts.line(numbers, "n", "v").html())
    assert spec["x"]["kind"] == "number"
    assert spec["x"]["labels"][:3] == ["0", "2.5", "5"]
    cats = [
        {"c": name, "v": float(i)}
        for i, name in enumerate(["north", "south", "east"])
    ]
    spec = parse_spec(charts.line(cats, "c", "v").html())
    assert spec["x"]["kind"] == "category"
    assert spec["x"]["labels"] == ["north", "south", "east"]


def test_one_point_is_drawn_in_the_middle():
    spec = parse_spec(charts.line([{"i": 1, "v": 5.0}], "i", "v").html())
    plot = spec["plot"]
    assert spec["x"]["px"][0] == pytest.approx(
        (plot["x0"] + plot["x1"]) / 2, abs=0.01
    )


def test_ticks_that_are_too_close_are_skipped():
    start = dt.date(2026, 1, 1)
    offsets = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 100]
    data = [
        {"day": start + dt.timedelta(days=o), "v": float(i)}
        for i, o in enumerate(offsets)
    ]
    root = parse_xml(charts.line(data, "day", "v").svg())
    labels = [e.text for e in classes(root, "bc-xt")]
    assert 1 <= len(labels) < len(offsets)
    assert len(labels) == len(set(labels))


def test_the_axis_includes_the_reference(rows):
    spec = parse_spec(
        charts.line(rows, "day", "revenue", reference=[500, 150]).html()
    )
    assert spec["y"]["max"] >= 500
    assert spec["refs"] == [500.0, 150.0]
    root = parse_xml(charts.line(rows, "day", "revenue", reference=150).svg())
    assert len(classes(root, "bc-ref")) == 1
    assert [e.text for e in classes(root, "bc-reflab")] == ["150"]


@pytest.mark.parametrize("bad", ["x", [1, "a"], True, float("nan")])
def test_a_bad_reference_is_an_error(rows, bad):
    with pytest.raises(ChartError, match="reference") as exc:
        charts.line(rows, "day", "revenue", reference=bad)
    assert exc.value.beanie_hint


def test_highlight_on_time_number_and_category(rows, days):
    root = parse_xml(
        charts.line(rows, "day", "revenue", highlight=(days[2], days[4])).svg()
    )
    band = classes(root, "bc-hl")[0]
    assert float(band.get("width") or "0") > 0
    numbers = [{"n": float(i), "v": float(i)} for i in range(6)]
    root = parse_xml(charts.line(numbers, "n", "v", highlight=(4, 1)).svg())
    assert float(classes(root, "bc-hl")[0].get("width") or "0") > 0
    cats = [{"c": c, "v": 1.0 + i} for i, c in enumerate("abcd")]
    root = parse_xml(charts.line(cats, "c", "v", highlight=("b", "c")).svg())
    assert len(classes(root, "bc-hl")) == 1


@pytest.mark.parametrize(
    "bad,pattern",
    [
        ((1, 2, 3), "highlight is a pair"),
        ("ab", "highlight is a pair"),
        (("zzz", "yyy"), "highlight on a time axis takes dates"),
        ((1, 2), "highlight on a time axis takes dates"),
    ],
)
def test_a_bad_highlight_is_an_error(rows, bad, pattern):
    with pytest.raises(ChartError, match=pattern) as exc:
        charts.line(rows, "day", "revenue", highlight=bad)
    assert exc.value.beanie_hint


def test_highlight_numbers_need_a_number_axis():
    numbers = [{"n": float(i), "v": float(i)} for i in range(6)]
    with pytest.raises(ChartError, match="numbers") as exc_num:
        charts.line(numbers, "n", "v", highlight=("a", "b"))
    assert exc_num.value.beanie_hint
    with pytest.raises(ChartError, match="not an x value") as exc_cat:
        charts.line(
            [{"c": "a", "v": 1.0}, {"c": "b", "v": 2.0}],
            "c",
            "v",
            highlight=("a", "q"),
        )
    assert exc_cat.value.beanie_hint


def test_the_end_label_of_the_accent_line(rows):
    root = parse_xml(
        charts.line(rows, "day", ["revenue", "orders"], accent="revenue").svg()
    )
    ends = classes(root, "bc-end")
    assert [e.text for e in ends] == ["190"]


def test_end_labels_that_collide_are_left_out(days):
    data = [{"day": d, "a": 10.0, "b": 10.1, "c": 10.2} for d in days]
    root = parse_xml(charts.line(data, "day", ["a", "b", "c"]).svg())
    assert len(classes(root, "bc-end")) == 1


def test_a_series_without_numbers_has_no_end_label(days):
    data = [{"day": d, "a": 1.0 + i, "b": None} for i, d in enumerate(days)]
    chart = charts.line(data, "day", ["a", "b"], accent="b")
    root = parse_xml(chart.svg())
    assert classes(root, "bc-end") == []


def test_tooltip_decimals_follow_the_values(days):
    for values, decimals in (
        ([1.0, 2.0], 0),
        ([1.5, 2.0], 1),
        ([1.25, 2.0], 2),
        ([1.123456, 2.0], 2),
    ):
        data = [
            {"day": d, "v": v} for d, v in zip(days, values * 5, strict=False)
        ]
        spec = parse_spec(
            charts.line(data[: len(values) * 2], "day", "v").html()
        )
        assert spec["y"]["fmt"]["d"] == decimals


def test_the_end_label_has_the_decimals_of_the_tooltip(days):
    data = [
        {"day": d, "a": v}
        for d, v in zip(days, [1.234, 2.5, 5.678], strict=False)
    ]
    chart = charts.line(data, "day", ["a"], accent="a")
    root = parse_xml(chart.svg())
    assert [e.text for e in classes(root, "bc-end")] == ["5.68"]
    assert parse_spec(chart.html())["y"]["fmt"]["d"] == 2


def test_the_description_names_the_range(rows):
    chart = charts.line(rows, "day", ["revenue", "orders"])
    assert (
        chart.description
        == "Line chart, 2 series, 10 points, from Sun 12 Oct 2025 to Tue 21 Oct 2025."
    )
    root = parse_xml(chart.svg())
    desc = [e for e in root.iter() if e.tag.endswith("desc")][0]
    assert desc.text == chart.description


def test_pandas_polars_and_arrow_give_the_same_chart(rows):
    pandas = pytest.importorskip("pandas")
    polars = pytest.importorskip("polars")
    pyarrow = pytest.importorskip("pyarrow")
    columns = {k: [r[k] for r in rows] for k in rows[0]}
    reference = charts.line(rows, "day", "revenue").svg()
    assert (
        charts.line(pandas.DataFrame(columns), "day", "revenue").svg()
        == reference
    )
    assert (
        charts.line(polars.DataFrame(columns), "day", "revenue").svg()
        == reference
    )
    assert (
        charts.line(pyarrow.table(columns), "day", "revenue").svg()
        == reference
    )


@pytest.mark.parametrize("value", HOSTILE_PARAMS)
def test_hostile_text_cannot_break_out(value):
    data = [
        {"label": f"{i}-{value}", "v": float(i + 1), "w": 2.0}
        for i in range(5)
    ]
    for chart in (
        charts.line(data, "label", ["v", "w"], title=value, subtitle=value),
        charts.line(
            [{**r, "g": value} for r in data],
            "label",
            "v",
            color="g",
            title=value,
        ),
    ):
        assert_no_unescaped_hostile(chart)
        for theme in ("light", "dark", "auto"):
            root = parse_xml(chart.svg(theme))
            assert not [e for e in root.iter() if e.tag.endswith("script")]
            for element in root.iter():
                assert not any(
                    name.startswith("on") for name in element.attrib
                )
        figure = ET.fromstring(chart.html())
        assert figure.tag == "figure"


# -- area, stacked area, percent area, and reference lines ------------


def test_an_area_is_closed_down_to_the_base(rows):
    root = parse_xml(charts.area(rows, "day", "revenue").svg())
    line = classes(root, "bc-line")[0]
    path = line.get("d")
    assert path is not None
    assert path.endswith("Z")
    assert "V" not in path
    points = path[:-1].replace("M", "L").split("L")[1:]
    assert len(points) == 20
    top, bottom = points[:10], points[10:]
    assert [p.split()[0] for p in bottom] == [
        p.split()[0] for p in reversed(top)
    ]
    assert {p.split()[1] for p in bottom} == {"496"}
    assert line.get("fill-opacity") == "0.18"
    assert (
        parse_spec(charts.area(rows, "day", "revenue").html())["type"]
        == "area"
    )


def test_an_area_with_a_gap_is_closed_per_run(days):
    data = [
        {"day": d, "v": v}
        for d, v in zip(days, [1, 2, None, 4, 5, 6, 7, 8, 9, 10], strict=True)
    ]
    path = classes(parse_xml(charts.area(data, "day", "v").svg()), "bc-line")[
        0
    ].get("d")
    assert path is not None
    assert path.count("Z") == 2


def test_stacked_areas_share_edges_and_the_axis_holds_the_total(rows):
    chart = charts.area(rows, "day", ["revenue", "orders"], stack=True)
    spec = parse_spec(chart.html())
    assert spec["stack"] == "stack"
    assert spec["y"]["min"] == 0
    assert spec["y"]["max"] >= 190 + 14
    root = parse_xml(chart.svg())
    lines = classes(root, "bc-line")
    assert len(lines) == 2
    assert not classes(root, "bc-dot")
    assert not classes(root, "bc-end")
    lower = lines[0].get("d")
    assert lower is not None
    assert lower.endswith("Z")


def test_stacked_tops_meet_the_edge_below(rows):
    root = parse_xml(
        charts.area(rows, "day", ["revenue", "orders"], stack=True).svg()
    )
    lower, upper = (
        (line.get("d") or "").rstrip("Z").split("L")
        for line in classes(root, "bc-line")
    )
    top_of_lower = [p.replace("M", "") for p in lower[:10]]
    back_of_upper = [p for p in reversed(upper[10:])]
    assert back_of_upper == top_of_lower


def test_percent_areas_run_from_zero_to_one_hundred(rows):
    chart = charts.area(rows, "day", ["revenue", "orders"], stack="percent")
    spec = parse_spec(chart.html())
    assert spec["y"]["max"] == 100
    assert spec["y"]["fmt"]["s"] == "%"
    assert spec["y"]["fmt"]["d"] == 1
    assert "%</td>" in chart.html()


def test_a_gap_in_a_stack_counts_as_zero(days):
    data = [
        {"day": d, "a": 1, "b": None if i == 2 else 2}
        for i, d in enumerate(days)
    ]
    chart = charts.area(data, "day", ["a", "b"], stack=True)
    lines = classes(parse_xml(chart.svg()), "bc-line")
    assert len(lines) == 2
    lower_d = lines[0].get("d") or ""
    upper_d = lines[1].get("d") or ""
    assert upper_d.count("M") == 1
    assert upper_d.endswith("Z")
    lower_top = [
        p.lstrip("M") for p in lower_d.rstrip("Z").split("L")[: len(days)]
    ]
    upper_top = [
        p.lstrip("M") for p in upper_d.rstrip("Z").split("L")[: len(days)]
    ]
    assert upper_top[2] == lower_top[2]
    assert float(upper_top[1].split()[1]) < float(lower_top[1].split()[1])


def test_stacked_areas_refuse_negative_numbers(rows):
    rows[0]["revenue"] = -1.0
    with pytest.raises(ChartError, match="at or above zero") as exc:
        charts.area(rows, "day", ["revenue", "orders"], stack=True)
    assert exc.value.beanie_hint


def test_a_stack_of_another_kind_is_an_error(rows):
    with pytest.raises(ChartError, match="stack is") as exc:
        charts.area(rows, "day", "revenue", stack="wide")
    assert exc.value.beanie_hint


def test_stack_false_is_a_plain_area(rows):
    spec = parse_spec(charts.area(rows, "day", "revenue", stack=False).html())
    assert spec["stack"] == "none"


def test_an_area_of_negative_numbers_is_filled_to_a_zero_on_the_axis(days):
    data = [{"day": d, "v": -3.0 - i} for i, d in enumerate(days)]
    spec = parse_spec(charts.area(data, "day", "v").html())
    assert spec["y"]["floor"] == "zero"
    assert spec["y"]["max"] == 0
    assert spec["y"]["min"] <= -12


def test_a_line_of_negative_numbers_may_leave_out_zero(days):
    data = [{"day": d, "v": -3.0 - i} for i, d in enumerate(days)]
    spec = parse_spec(charts.line(data, "day", "v").html())
    assert spec["y"]["floor"] == "data"
    assert spec["y"]["max"] < 0


@pytest.mark.parametrize("value", [250, -5])
def test_a_percent_area_refuses_a_reference_outside_zero_to_hundred(
    rows, value
):
    with pytest.raises(ChartError, match="reference") as caught:
        charts.area(
            rows,
            "day",
            ["revenue", "orders"],
            stack="percent",
            reference=value,
        )
    assert caught.value.beanie_hint


def test_a_percent_area_keeps_a_reference_inside_the_range(rows):
    chart = charts.area(
        rows, "day", ["revenue", "orders"], stack="percent", reference=50
    )
    assert 50.0 in _ref_ys(chart)


def test_a_stacked_area_with_a_negative_reference_keeps_the_line_in_the_plot(
    rows,
):
    chart = charts.area(
        rows, "day", ["revenue", "orders"], stack=True, reference=[-10, 0]
    )
    ys = _ref_ys(chart)
    assert ys[-10.0] > ys[0.0]
    axisline = classes(parse_xml(chart.svg()), "bc-axisline")[0]
    match = re.match(r"M[-0-9.]+ ([-0-9.]+)H", axisline.get("d") or "")
    assert match is not None
    bottom = float(match[1])
    assert ys[0.0] < bottom
    assert ys[-10.0] <= bottom

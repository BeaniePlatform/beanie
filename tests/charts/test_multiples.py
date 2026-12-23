"""Unit tests for small-multiples charts."""

from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET

import pytest

from beanie import charts
from beanie.charts import ChartKind
from beanie.exceptions import ChartError
from tests.charts.helpers import (
    HOSTILE_PARAMS,
    assert_no_unescaped_hostile,
    classes,
    parse_spec,
    parse_xml,
)

pytestmark = pytest.mark.unit

WEEKS = [dt.date(2026, 9, 7) + dt.timedelta(days=7 * i) for i in range(6)]
CUSTOMERS = ["Acme", "Birch", "Cedar"]


def _rows(
    skip: set[tuple[str, int]] | tuple[()] = (),
) -> list[dict[str, object]]:
    return [
        {
            "customer": customer,
            "week": week,
            "revenue": 100.0 * (c + 1) + 10 * i,
            "orders": 10.0 * (c + 1) + i,
            "channel": "web" if c != 1 else "shop",
        }
        for c, customer in enumerate(CUSTOMERS)
        for i, week in enumerate(WEEKS)
        if (customer, i) not in skip
    ]


def _figure(chart: charts.Chart) -> ET.Element:
    return parse_xml(chart.html())


def test_one_panel_per_value_of_by_in_the_order_of_the_data():
    chart = charts.multiples(
        _rows(),
        "week",
        ["revenue", "orders"],
        by="customer",
        title="By customer",
    )
    spec = parse_spec(chart.html())
    assert spec["type"] == "multiples"
    assert spec["v"] == 1
    assert spec["stack"] == "none"
    assert [p["title"] for p in spec["panels"]] == CUSTOMERS
    root = _figure(chart)
    assert len(classes(root, "bc-line")) == 6
    assert len(classes(root, "bc-hit")) == 3
    assert len(classes(root, "bc-cross")) == 3
    assert [e.text for e in classes(root, "bc-title")] == ["By customer"]
    assert [e.text for e in classes(root, "bc-panel-title")] == CUSTOMERS


def test_the_marks_know_their_panel_and_series():
    root = _figure(
        charts.multiples(_rows(), "week", ["revenue", "orders"], by="customer")
    )
    lines = classes(root, "bc-line")
    assert sorted({(e.get("data-p"), e.get("data-s")) for e in lines}) == [
        (str(p), str(s)) for p in range(3) for s in range(2)
    ]
    for name in ("bc-hit", "bc-cross", "bc-grid", "bc-yaxis"):
        found = sorted(e.get("data-p") or "" for e in classes(root, name))
        assert found == ["0", "1", "2"]
    for dot in classes(root, "bc-dot"):
        assert dot.get("data-p") in {"0", "1", "2"}
        assert dot.get("data-i") is not None


def test_panels_do_not_overlap_and_stay_inside_the_picture():
    spec = parse_spec(
        charts.multiples(_rows(), "week", "revenue", by="customer").html()
    )
    boxes = [p["plot"] for p in spec["panels"]]
    for box in boxes:
        assert 0 <= box["x0"] < box["x1"] <= spec["w"]
        assert 0 <= box["y0"] < box["y1"] <= spec["h"]
    for first in range(len(boxes)):
        for second in range(first + 1, len(boxes)):
            a, b = boxes[first], boxes[second]
            assert (
                a["x1"] <= b["x0"]
                or b["x1"] <= a["x0"]
                or a["y1"] <= b["y0"]
                or b["y1"] <= a["y0"]
            )


def test_the_value_scale_is_shared_by_every_panel():
    chart = charts.multiples(
        _rows(), "week", ["revenue", "orders"], by="customer"
    )
    spec = parse_spec(chart.html())
    highest = max(
        float(v)
        for c in _rows()
        for v in (c["revenue"], c["orders"])
        if isinstance(v, (int, float))
    )
    assert spec["y"]["max"] >= highest
    assert spec["y"]["min"] == 0
    root = _figure(chart)
    counts = {len(classes(grid, "bc-gl")) for grid in classes(root, "bc-grid")}
    assert len(counts) == 1
    ticks = [
        [t.text for t in classes(a, "bc-yt")]
        for a in classes(root, "bc-yaxis")
    ]
    assert ticks[0] == ticks[1] == ticks[2]


def test_a_panel_with_smaller_numbers_is_drawn_lower_on_the_shared_scale():
    chart = charts.multiples(_rows(), "week", "revenue", by="customer")
    root = _figure(chart)
    lines = {e.get("data-p"): e for e in classes(root, "bc-line")}

    def top(path: ET.Element) -> float:
        return min(
            float(y)
            for _, y in re.findall(
                r"([ML])[\d.]+ ([\d.]+)", path.get("d") or ""
            )
        )

    spec = parse_spec(chart.html())
    heights = [
        p["plot"]["y1"] - top(lines[str(i)])
        for i, p in enumerate(spec["panels"])
    ]
    assert heights[0] < heights[1] < heights[2]


def test_missing_weeks_are_gaps_on_the_common_x_axis():
    chart = charts.multiples(
        _rows(skip={("Birch", 2), ("Birch", 3)}),
        "week",
        "revenue",
        by="customer",
    )
    spec = parse_spec(chart.html())
    birch = spec["panels"][1]
    assert birch["series"][0]["values"][2] is None
    assert birch["series"][0]["values"][3] is None
    assert len(birch["x"]["px"]) == len(WEEKS)
    assert birch["x"]["labels"] == spec["panels"][0]["x"]["labels"]
    lines = [
        e for e in classes(_figure(chart), "bc-line") if e.get("data-p") == "1"
    ]
    assert (lines[0].get("d") or "").count("M") == 2


def test_color_makes_the_same_series_in_every_panel():
    chart = charts.multiples(
        _rows(skip={("Acme", 1)}),
        "week",
        "revenue",
        by="customer",
        color="channel",
    )
    spec = parse_spec(chart.html())
    names = [[s["name"] for s in p["series"]] for p in spec["panels"]]
    assert names[0] == names[1] == names[2] == ["web", "shop"]
    assert all(v is None for v in spec["panels"][0]["series"][1]["values"])
    assert all(v is None for v in spec["panels"][1]["series"][0]["values"])
    assert [s["color"] for s in spec["panels"][0]["series"]] == ["s1", "s2"]


def test_one_legend_for_all_panels_only_from_two_series_on():
    two = _figure(
        charts.multiples(_rows(), "week", ["revenue", "orders"], by="customer")
    )
    one = _figure(charts.multiples(_rows(), "week", "revenue", by="customer"))
    assert [e.text for e in classes(two, "bc-lg-name")] == [
        "revenue",
        "orders",
    ]
    assert classes(one, "bc-lg") == []


def test_an_accent_series_is_red_over_gray_in_every_panel():
    spec = parse_spec(
        charts.multiples(
            _rows(),
            "week",
            ["revenue", "orders"],
            by="customer",
            accent="orders",
        ).html()
    )
    for panel in spec["panels"]:
        assert [(s["color"], s["role"]) for s in panel["series"]] == [
            ("ctx", "context"),
            ("accent", "accent"),
        ]


def test_area_panels_are_closed_shapes():
    root = _figure(
        charts.multiples(
            _rows(), "week", "revenue", by="customer", kind=ChartKind.AREA
        )
    )
    for line in classes(root, "bc-line"):
        assert (line.get("d") or "").endswith("Z")
        assert line.get("fill-opacity") == "0.18"


def test_bar_panels_have_one_bar_per_category_and_series():
    chart = charts.multiples(
        _rows(),
        "week",
        ["revenue", "orders"],
        by="customer",
        kind=ChartKind.BAR,
    )
    root = _figure(chart)
    bars = classes(root, "bc-bar")
    assert len(bars) == 3 * 6 * 2
    assert {b.get("data-p") for b in bars} == {"0", "1", "2"}
    spec = parse_spec(chart.html())
    assert spec["y"]["floor"] == "zero"
    first = [
        b for b in bars if b.get("data-p") == "0" and b.get("data-s") == "0"
    ]
    xs = [float(b.get("x") or "0") for b in first]
    assert xs == sorted(xs)
    centers = spec["panels"][0]["x"]["px"]
    assert all(
        abs(
            float(first[i].get("x") or "0")
            + float(first[i].get("width") or "0") / 2
            - centers[i]
        )
        < 40
        for i in range(6)
    )


def test_a_line_with_negative_numbers_uses_the_data_floor():
    data = _rows()
    data[0]["revenue"] = -50.0
    spec = parse_spec(
        charts.multiples(data, "week", "revenue", by="customer").html()
    )
    assert spec["y"]["floor"] == "data"
    assert spec["y"]["min"] < 0


def test_many_panels_make_a_grid():
    data = [
        {"g": f"g{i}", "t": t, "v": float(i + t)}
        for i in range(9)
        for t in range(5)
    ]
    chart = charts.multiples(data, "t", "v", by="g", height=900)
    spec = parse_spec(chart.html())
    assert len(spec["panels"]) == 9
    assert len({p["plot"]["y0"] for p in spec["panels"]}) == 3
    assert len({p["plot"]["x0"] for p in spec["panels"]}) == 3


def test_a_single_x_value_is_drawn_in_the_middle():
    chart = charts.multiples(
        [{"g": "a", "t": 1, "v": 1.0}, {"g": "b", "t": 1, "v": 2.0}],
        "t",
        "v",
        by="g",
    )
    spec = parse_spec(chart.html())
    for panel in spec["panels"]:
        box = panel["plot"]
        assert panel["x"]["px"] == [round((box["x0"] + box["x1"]) / 2, 2)]


def test_numbers_on_the_x_axis_are_placed_by_value():
    data = [{"g": "a", "t": t, "v": float(t)} for t in (0, 1, 10)]
    spec = parse_spec(charts.multiples(data, "t", "v", by="g").html())
    px = spec["panels"][0]["x"]["px"]
    assert px[1] - px[0] == pytest.approx((px[2] - px[0]) / 10, abs=0.05)


def test_the_static_picture_has_no_script_hit_area_or_cross():
    svg = charts.multiples(_rows(), "week", "revenue", by="customer").svg()
    assert "<script" not in svg
    assert "bc-hit" not in svg
    assert "bc-cross" not in svg
    parse_xml(svg)


def test_the_html_has_the_tip_the_tools_the_note_and_a_table_of_every_panel():
    markup = charts.multiples(
        _rows(), "week", ["revenue", "orders"], by="customer", title="T"
    ).html()
    assert 'data-beanie-chart="multiples"' in markup
    assert 'class="bc-tip"' in markup
    assert 'data-act="svg"' in markup
    assert "Scale follows the visible lines" in markup
    match = re.search(r"<thead>.*?</thead>", markup, re.S)
    assert match is not None
    head = match.group(0)
    assert head.count("<th ") == 1 + 3 * 2
    for customer in CUSTOMERS:
        assert f"{customer} / revenue" in head


def test_the_table_of_one_series_is_named_by_the_panels():
    markup = charts.multiples(_rows(), "week", "revenue", by="customer").html()
    match = re.search(r"<thead>.*?</thead>", markup, re.S)
    assert match is not None
    head = match.group(0)
    assert head.count("<th ") == 4
    assert ">Acme<" in head


def test_the_note_says_bars_for_bars():
    markup = charts.multiples(
        _rows(), "week", "revenue", by="customer", kind=ChartKind.BAR
    ).html()
    assert "Scale follows the visible bars" in markup


def test_errors_are_chart_errors_that_name_the_problem():
    cases = [
        (
            lambda: charts.multiples(_rows(), "week", "revenue", by="nope"),
            "nope",
        ),
        (
            lambda: charts.multiples(_rows(), "week", "nope", by="customer"),
            "nope",
        ),
        (
            lambda: charts.multiples(
                _rows(), "week", "revenue", by="customer", kind="pie"
            ),
            "kind",
        ),
        (
            lambda: charts.multiples(
                [{"g": "a", "t": 1, "v": None}], "t", "v", by="g"
            ),
            "no numbers",
        ),
        (
            lambda: charts.multiples(
                [{"g": i, "t": 1, "v": 1.0} for i in range(37)],
                "t",
                "v",
                by="g",
            ),
            "at most 36",
        ),
        (
            lambda: charts.multiples(
                [
                    {"g": "a", "t": t, "c": c, "v": 1.0}
                    for t in range(2)
                    for c in range(9)
                ],
                "t",
                "v",
                by="g",
                color="c",
            ),
            "at most 8",
        ),
        (
            lambda: charts.multiples(
                [
                    {"g": i, "t": t, "v": 1.0}
                    for i in range(30)
                    for t in range(3)
                ],
                "t",
                "v",
                by="g",
            ),
            "too small",
        ),
        (
            lambda: charts.multiples(
                _rows(), "week", "revenue", by="customer", accent="x"
            ),
            "accent",
        ),
        (
            lambda: charts.multiples(
                _rows(), "week", "revenue", by="customer", height=5
            ),
            "height",
        ),
    ]
    for call, pattern in cases:
        with pytest.raises(ChartError, match=pattern) as exc:
            call()
        assert exc.value.beanie_hint


def test_a_missing_panel_value_is_a_panel_of_its_own():
    data = _rows()
    data[0]["customer"] = None
    spec = parse_spec(
        charts.multiples(data, "week", "revenue", by="customer").html()
    )
    assert spec["panels"][0]["title"] == ""


def test_the_x_column_must_have_one_kind_of_values_in_all_panels():
    data = [
        {"g": "a", "t": 1, "v": 1.0},
        {"g": "a", "t": 2, "v": 2.0},
        {"g": "b", "t": "x", "v": 3.0},
        {"g": "b", "t": "y", "v": 4.0},
    ]
    with pytest.raises(ChartError, match="kinds") as exc:
        charts.multiples(data, "t", "v", by="g")
    assert exc.value.beanie_hint


@pytest.mark.parametrize("hostile", HOSTILE_PARAMS)
def test_hostile_text_stays_text(hostile):
    data = [
        {"g": hostile, "t": t, "v": float(t), "c": hostile if t % 2 else "b"}
        for t in range(3)
    ] + [{"g": "plain", "t": t, "v": 2.0 * t, "c": "b"} for t in range(3)]
    for kwargs in ({"y": "v"}, {"y": "v", "color": "c"}):
        chart = charts.multiples(
            data, "t", by="g", title=hostile, subtitle=hostile, **kwargs
        )
        assert_no_unescaped_hostile(chart)


def test_a_bar_panel_over_200_categories_is_refused():
    data = [{"g": "a", "t": t, "v": 1.0} for t in range(201)]
    with pytest.raises(ChartError, match="at most 200") as exc:
        charts.multiples(data, "t", "v", by="g", kind=ChartKind.BAR)
    assert exc.value.beanie_hint


def test_the_tooltip_has_the_decimals_the_numbers_need():
    data = [{"g": "a", "t": t, "v": 1.25 + t} for t in range(3)]
    spec = parse_spec(charts.multiples(data, "t", "v", by="g").html())
    assert spec["y"]["fmt"]["d"] == 2
    data = [{"g": "a", "t": t, "v": 1.5 + t} for t in range(3)]
    spec = parse_spec(charts.multiples(data, "t", "v", by="g").html())
    assert spec["y"]["fmt"]["d"] == 1


def test_category_labels_on_the_x_axis_are_spread_evenly():
    data = [
        {"g": "a", "t": name, "v": float(i)}
        for i, name in enumerate(["north", "south", "east"])
    ]
    spec = parse_spec(charts.multiples(data, "t", "v", by="g").html())
    px = spec["panels"][0]["x"]["px"]
    assert spec["panels"][0]["x"]["kind"] == "category"
    assert px[1] - px[0] == pytest.approx(px[2] - px[1], abs=0.05)


def test_a_gap_in_a_bar_panel_has_no_bar():
    data = _rows(skip={("Acme", 2)})
    chart = charts.multiples(
        data, "week", "revenue", by="customer", kind=ChartKind.BAR
    )
    first = [
        b for b in classes(_figure(chart), "bc-bar") if b.get("data-p") == "0"
    ]
    assert [b.get("data-i") for b in first] == ["0", "1", "3", "4", "5"]


def test_dots_are_left_out_when_a_panel_has_many_points_or_there_are_many_marks():
    many = [{"g": "a", "t": t, "v": float(t)} for t in range(500)]
    assert not classes(
        _figure(charts.multiples(many, "t", "v", by="g")), "bc-dot"
    )
    crowded = [
        {"g": f"g{p}", "t": t, "v": float(t + p), "w": float(t)}
        for p in range(4)
        for t in range(400)
    ]
    chart = charts.multiples(crowded, "t", ["v", "w"], by="g", height=900)
    assert not classes(_figure(chart), "bc-dot")
    assert len(classes(_figure(chart), "bc-line")) == 8


def test_a_narrow_chart_uses_fewer_columns_so_panels_stay_readable():
    fourteen = [
        {"g": f"g{p}", "t": t, "v": float(t + 1)}
        for p in range(14)
        for t in range(3)
    ]
    wide_spec = parse_spec(
        charts.multiples(
            fourteen, "t", "v", by="g", width=1000, height=620
        ).html()
    )
    narrow_spec = parse_spec(
        charts.multiples(
            fourteen, "t", "v", by="g", width=420, height=760
        ).html()
    )
    columns_wide = len(
        {round(p["plot"]["x0"], 1) for p in wide_spec["panels"]}
    )
    columns_narrow = len(
        {round(p["plot"]["x0"], 1) for p in narrow_spec["panels"]}
    )
    assert columns_wide == 4
    assert columns_narrow == 3
    assert all(
        p["plot"]["x1"] - p["plot"]["x0"] >= 60.0
        for p in narrow_spec["panels"]
    )

    five = [
        {"g": f"g{p}", "t": t, "v": float(t + 1)}
        for p in range(5)
        for t in range(3)
    ]
    single_col_spec = parse_spec(
        charts.multiples(five, "t", "v", by="g", width=200, height=900).html()
    )
    assert (
        len({round(p["plot"]["x0"], 1) for p in single_col_spec["panels"]})
        == 1
    )


def test_bar_panels_of_negative_numbers_keep_zero_on_the_shared_axis():
    data = [
        {"k": k, "g": g, "v": -v}
        for g, vs in (("a", (9, 7)), ("b", (3, 8)))
        for k, v in zip("xy", vs, strict=True)
    ]
    chart = charts.multiples(
        data, "k", "v", "g", kind=ChartKind.BAR, width=800, height=500
    )
    spec = parse_spec(chart.html())
    assert spec["y"]["max"] == 0
    assert spec["y"]["min"] <= -9


def test_a_table_of_many_panels_is_long_not_wide():
    data = [
        {"w": w, "g": f"g{g}", "v": w + g} for g in range(9) for w in range(3)
    ]
    html = charts.multiples(
        data, "w", "v", "g", width=1600, height=1000
    ).html()
    table = html[html.index("<table") :]
    head = table[: table.index("</thead>")]
    assert head.count('<th scope="col">') == 3
    assert '<th scope="col">Series</th>' in head
    assert '<th scope="row">g8</th>' in table
    assert table.count("<tr>") == 1 + 27


def test_small_numbers_keep_significant_digits_and_match_line_table() -> None:
    values = [0.001, 0.002, 0.003, 0.004, 0.005, 0.006]
    line_rows = [
        {"week": week, "rate": val}
        for week, val in zip(WEEKS, values, strict=True)
    ]
    multi_rows = [
        {"customer": customer, "week": week, "rate": val}
        for customer in ("Acme", "Birch")
        for week, val in zip(WEEKS, values, strict=True)
    ]
    line_chart = charts.line(line_rows, "week", "rate")
    multi_chart = charts.multiples(multi_rows, "week", "rate", by="customer")

    line_spec = parse_spec(line_chart.html())
    multi_spec = parse_spec(multi_chart.html())
    assert multi_spec["y"]["fmt"]["d"] == 3
    assert multi_spec["y"]["fmt"]["d"] == line_spec["y"]["fmt"]["d"]

    line_cells = re.findall(r"<td>([^<]*)</td>", line_chart.html())
    multi_cells = re.findall(r"<td>([^<]*)</td>", multi_chart.html())
    expected = [f"{v:.3f}" for v in values]
    assert line_cells == expected
    assert multi_cells == [c for c in expected for _ in range(2)]
    assert "0.00" not in multi_cells


def test_very_small_numbers_never_round_to_zero_in_multiples_table() -> None:
    rows = [
        {"customer": customer, "week": WEEKS[0], "rate": 0.00012}
        for customer in ("Acme", "Birch")
    ] + [
        {"customer": customer, "week": WEEKS[1], "rate": 0.5}
        for customer in ("Acme", "Birch")
    ]
    chart = charts.multiples(rows, "week", "rate", by="customer")
    spec = parse_spec(chart.html())
    assert spec["y"]["fmt"]["d"] == 5
    cells = re.findall(r"<td>([^<]*)</td>", chart.html())
    assert "0.00012" in cells
    assert "0.00" not in cells

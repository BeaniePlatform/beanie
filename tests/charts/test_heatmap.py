"""Feature tests for heatmap charts."""

from __future__ import annotations

import pytest

from beanie import charts
from beanie.exceptions import ChartError
from tests.charts.helpers import (
    HOSTILE_PARAMS,
    assert_no_unescaped_hostile,
    auto_theme_vars,
    classes,
    parse_spec,
    parse_xml,
)

pytestmark = pytest.mark.feature

GRID = [
    {"day": d, "hour": h, "n": n}
    for d, h, n in [
        ("Mon", "09", 1),
        ("Mon", "10", 5),
        ("Tue", "09", 9),
        ("Tue", "10", None),
    ]
]


def test_one_cell_per_number_and_a_gap_stays_empty():
    chart = charts.heatmap(GRID, "hour", "day", "n", title="Load")
    root = parse_xml(chart.svg())
    cells = classes(root, "bc-cell")
    assert len(cells) == 3
    assert cells[0].get("data-tip") == "Mon / 09: 1"
    spec = parse_spec(chart.html())
    assert spec["type"] == "heatmap"
    assert spec["cells"] == {
        "rows": ["Mon", "Tue"],
        "cols": ["09", "10"],
        "values": [[1.0, 5.0], [9.0, None]],
        "min": 1.0,
        "max": 9.0,
    }
    assert set(spec) == {"v", "type", "w", "h", "cells"}


def test_the_ramp_follows_the_size():
    chart = charts.heatmap(GRID, "hour", "day", "n")
    light_tokens, _ = auto_theme_vars(chart)
    root = parse_xml(chart.svg())
    fills = [c.get("fill") for c in classes(root, "bc-cell")]
    assert fills[0] == light_tokens["seq-1"]
    assert fills[2] == light_tokens["seq-7"]


def test_equal_numbers_get_the_middle_step():
    rows = [{"a": "x", "b": "y", "v": 3}, {"a": "z", "b": "y", "v": 3}]
    chart = charts.heatmap(rows, "a", "b", "v")
    light_tokens, _ = auto_theme_vars(chart)
    root = parse_xml(chart.svg())
    assert {c.get("fill") for c in classes(root, "bc-cell")} == {
        light_tokens["seq-4"]
    }


def test_the_key_and_the_labels_are_drawn():
    root = parse_xml(charts.heatmap(GRID, "hour", "day", "n").svg())
    assert len(classes(root, "bc-scale")) == 1
    assert [t.text for t in classes(root, "bc-yt")] == ["Mon", "Tue"]
    assert [t.text for t in classes(root, "bc-xt")] == ["09", "10"]


def test_dense_grids_thin_the_labels_and_drop_the_gap():
    rows = [
        {"r": f"r{i}", "c": f"c{j}", "v": i + j}
        for i in range(60)
        for j in range(60)
    ]
    root = parse_xml(charts.heatmap(rows, "c", "r", "v", width=600).svg())
    assert len(classes(root, "bc-xt")) < 60
    assert len(classes(root, "bc-yt")) < 60
    assert classes(root, "bc-cell")[0].get("rx") == "0"


def test_a_cell_twice_is_an_error():
    with pytest.raises(ChartError, match="appears twice") as exc:
        charts.heatmap(GRID + GRID[:1], "hour", "day", "n")
    assert exc.value.beanie_hint


def test_no_numbers_is_an_error():
    with pytest.raises(ChartError, match="no numbers") as exc:
        charts.heatmap([{"a": "x", "b": "y", "v": None}], "a", "b", "v")
    assert exc.value.beanie_hint


def test_too_many_rows_is_an_error():
    rows = [{"a": "x", "b": str(i), "v": 1} for i in range(201)]
    with pytest.raises(ChartError, match="at most 200 rows") as exc:
        charts.heatmap(rows, "a", "b", "v")
    assert exc.value.beanie_hint


def test_too_many_cells_is_an_error():
    rows = [
        {"a": f"a{i}", "b": f"b{j}", "v": 1}
        for i in range(100)
        for j in range(51)
    ]
    with pytest.raises(ChartError, match="at most 5000 cells") as exc:
        charts.heatmap(rows, "a", "b", "v")
    assert exc.value.beanie_hint


def test_cells_too_small_is_an_error():
    rows = [
        {"a": f"a{i}", "b": f"b{j}", "v": 1}
        for i in range(200)
        for j in range(5)
    ]
    with pytest.raises(ChartError, match="too small") as exc:
        charts.heatmap(rows, "a", "b", "v", width=400, height=300)
    assert exc.value.beanie_hint


def test_a_tiny_chart_is_an_error():
    with pytest.raises(ChartError, match="too small for") as exc:
        charts.heatmap(
            GRID,
            "hour",
            "day",
            "n",
            width=200,
            height=200,
            title="T",
            subtitle="S",
        )
    assert exc.value.beanie_hint


def test_the_table_is_a_matrix():
    html = charts.heatmap(GRID, "hour", "day", "n").html()
    assert '<th scope="col">09</th>' in html
    assert '<th scope="row">Tue</th>' in html
    assert "<td></td>" in html
    assert "<td>9</td>" in html


@pytest.mark.parametrize("hostile", HOSTILE_PARAMS)
def test_hostile_text_stays_text(hostile):
    rows = [
        {"a": hostile, "b": hostile, "v": 1},
        {"a": "x", "b": "y", "v": 2},
    ]
    chart = charts.heatmap(rows, "a", "b", "v", title=hostile)
    assert_no_unescaped_hostile(chart)


def test_a_wide_grid_has_a_table_with_the_longer_side_down():
    rows = [
        {"customer": c, "week": f"w{w}", "n": w}
        for c in ("a", "b")
        for w in range(14)
    ]
    html = charts.heatmap(rows, "week", "customer", "n").html()
    table = html[html.index("<table") :]
    head = table[: table.index("</thead>")]
    assert head.count('<th scope="col">') == 3
    assert '<th scope="col">week</th>' in head
    assert '<th scope="row">w13</th>' in table
    assert "<td>13</td>" in table

"""Unit tests for the folded notebook kernel chart helper reusing `beanie.charts`."""

from __future__ import annotations

import datetime as dt
import json
import math
from decimal import Decimal
from typing import Any

import pytest
from bson import Binary, DBRef, ObjectId
from bson.decimal128 import Decimal128
from pydantic import BaseModel, field_serializer

from beanie._cells import describe
from beanie.exceptions import ChartError
from beanie.notebook import NotebookLimits
from beanie.notebook._kernel import values as kernel_values
from beanie.notebook._kernel.chart import Chart
from beanie.platform.admin._notebooks import (
    CHART_MIME,
    _ipynb_output,
    chart_html,
    clean_chart,
    drawn,
)

pytestmark = pytest.mark.unit

DEFAULT_LIMITS = NotebookLimits()


class DailySales(BaseModel):
    day: str
    revenue: float
    region: str = "North"


def _render_single(
    chart: Chart, cell_id: str = "cell-one"
) -> tuple[dict[str, Any], str]:
    assert len(chart.sink) == 1
    raw = chart.sink[0]
    assert json.loads(json.dumps(raw)) == raw
    assert "<svg" not in json.dumps(raw)
    cleaned = clean_chart(raw, DEFAULT_LIMITS)
    assert cleaned is not None
    assert cleaned["type"] == "chart"
    html = str(chart_html(cleaned, cell_id, 0))
    return raw, html


def test_bar_draws_dict_sugar_and_renders_via_charts_engine() -> None:
    chart = Chart()
    chart.bar({"Mon": 12, "Tue": 18}, title="Daily")
    _, html = _render_single(chart)
    assert "<figure" in html
    assert "data-beanie-chart" in html
    assert html.count('class="bc-bar"') == 2
    assert "Daily" in html
    assert "Mon" in html
    assert "Tue" in html


def test_bar_draws_list_of_numbers_sugar() -> None:
    chart = Chart()
    chart.bar([10, 25, 15], title="Counts")
    _, html = _render_single(chart)
    assert "<figure" in html
    assert "Counts" in html
    assert html.count('class="bc-bar"') == 3
    for expected in ("0", "1", "2", "10", "25", "15"):
        assert expected in html


def test_bar_infers_x_and_y_from_models_and_accepts_decimal_and_decimal128() -> (
    None
):
    chart = Chart()
    chart.bar(
        [
            DailySales(day="Mon", revenue=12.5),
            DailySales(day="Tue", revenue=19.0),
        ]
    )
    _, html = _render_single(chart)
    assert html.count('class="bc-bar"') == 2
    assert "Mon" in html
    assert "Tue" in html

    decimal_chart = Chart()
    decimal_chart.bar(
        [
            {"day": "Wed", "revenue": Decimal("14.25")},
            {"day": "Thu", "revenue": Decimal128("21.75")},
        ],
        x="day",
        y="revenue",
    )
    _, decimal_html = _render_single(decimal_chart)
    assert decimal_html.count('class="bc-bar"') == 2
    assert "Wed" in decimal_html
    assert "Thu" in decimal_html


def test_bar_forwards_beanie_charts_options_and_panel_renders_them() -> None:
    rows = [
        {"day": "Mon", "revenue": 10, "region": "North"},
        {"day": "Mon", "revenue": 20, "region": "South"},
        {"day": "Tue", "revenue": 15, "region": "North"},
        {"day": "Tue", "revenue": 25, "region": "South"},
    ]
    stacked = Chart()
    stacked.bar(
        rows,
        x="day",
        y="revenue",
        color="region",
        accent="North",
        stack=True,
        title="Sales",
        subtitle="Fourth quarter",
        reference=30,
        width=800,
        height=400,
    )
    _, stacked_html = _render_single(stacked)

    unstacked = Chart()
    unstacked.bar(
        rows,
        x="day",
        y="revenue",
        color="region",
        accent="North",
        stack=False,
        title="Sales",
        subtitle="Fourth quarter",
        reference=30,
        width=800,
        height=400,
    )
    _, unstacked_html = _render_single(unstacked)

    assert "Sales" in stacked_html
    assert "Fourth quarter" in stacked_html
    assert "North" in stacked_html
    assert "South" in stacked_html
    assert "0 0 800 400" in stacked_html
    assert "bc-ref" in stacked_html
    assert "bc-accent" in stacked_html
    assert "bc-muted" in stacked_html
    assert stacked_html != unstacked_html


def test_bar_rejects_unknown_option_through_engine() -> None:
    chart = Chart()
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        chart.bar({"Mon": 12, "Tue": 18}, unknown_option=True)


def test_line_forwards_beanie_charts_options_and_panel_renders_them() -> None:
    rows = [
        {"day": "Mon", "revenue": 10, "region": "North"},
        {"day": "Tue", "revenue": 22, "region": "North"},
        {"day": "Mon", "revenue": 14, "region": "South"},
        {"day": "Tue", "revenue": 18, "region": "South"},
    ]
    chart = Chart()
    chart.line(
        rows,
        x="day",
        y="revenue",
        color="region",
        accent="South",
        title="Trend",
        subtitle="Weekly",
        reference=15,
        width=760,
        height=380,
    )
    _, html = _render_single(chart)
    assert "bc-line" in html
    assert "bc-ref" in html
    assert 'class="bc-bar"' not in html
    assert "Trend" in html
    assert "Weekly" in html
    assert "North" in html
    assert "South" in html
    assert "0 0 760 380" in html


def test_hist_draws_number_list_and_forwards_options() -> None:
    chart = Chart()
    chart.hist(
        [1, 2, 2, 3, 4, 5, 5, 6],
        bins=4,
        title="Prices",
        subtitle="USD",
        width=720,
        height=360,
    )
    _, html = _render_single(chart)
    assert html.count('class="bc-bar"') == 4
    assert "Prices" in html
    assert "USD" in html
    assert "0 0 720 360" in html


def test_nan_is_treated_as_a_gap_by_engine_rule() -> None:
    chart = Chart()
    chart.bar({"Mon": 10.0, "Tue": math.nan, "Wed": 15.0})
    _, html = _render_single(chart)
    assert "<figure" in html
    assert html.count('class="bc-bar"') == 2
    assert "Mon" in html
    assert "Wed" in html


def test_infinity_out_of_range_and_empty_data_raise_beanie_chart_error_with_hint() -> (
    None
):
    chart = Chart()

    with pytest.raises(ChartError, match="infinity") as inf_exc:
        chart.bar({"Mon": math.inf})
    assert "Remove the rows with an infinity" in (
        inf_exc.value.beanie_hint or ""
    )

    with pytest.raises(ChartError, match="scale the data first") as huge_exc:
        chart.bar({"Mon": 1e16})
    assert "Divide or multiply the column" in (
        huge_exc.value.beanie_hint or ""
    )

    with pytest.raises(ChartError, match="scale the data first") as tiny_exc:
        chart.bar({"Mon": 1e-7})
    assert "Divide or multiply the column" in (
        tiny_exc.value.beanie_hint or ""
    )

    with pytest.raises(ChartError, match="no numbers to draw") as empty_exc:
        chart.bar({})
    assert "Give at least one row with a number" in (
        empty_exc.value.beanie_hint or ""
    )


def test_cell_chart_input_errors_raise_chart_error_with_message_and_hint() -> (
    None
):
    chart = Chart()

    with pytest.raises(ChartError, match="x and y") as dict_xy:
        chart.bar({"Mon": 12}, x="Mon")
    assert "chart.bar(data)" in (dict_xy.value.beanie_hint or "")

    with pytest.raises(ChartError, match="x and y") as list_xy:
        chart.bar([10, 20], y="value")
    assert "chart.bar(data)" in (list_xy.value.beanie_hint or "")

    with pytest.raises(ChartError, match="needs numbers") as bool_exc:
        chart.bar({"Mon": True})
    assert "Convert the column to numbers" in (
        bool_exc.value.beanie_hint or ""
    )

    with pytest.raises(ChartError, match="int") as bad_type:
        chart.bar(42)
    assert "dict" in (bad_type.value.beanie_hint or "")

    with pytest.raises(ChartError, match="revenue") as missing_col:
        chart.bar([{"day": "Mon"}], x="day", y="revenue")
    assert "column that the data has" in (missing_col.value.beanie_hint or "")

    with pytest.raises(ChartError, match="no numbers to draw") as empty_hist:
        chart.hist([])
    assert "Give at least one row with a number" in (
        empty_hist.value.beanie_hint or ""
    )

    with pytest.raises(ChartError, match="1 to 200") as zero_bins:
        chart.hist([1, 2, 3], bins=0)
    assert "whole number of bars" in (zero_bins.value.beanie_hint or "")


def test_hostile_title_and_label_are_escaped_in_rendered_html() -> None:
    chart = Chart()
    chart.bar(
        {"<img src=x onerror=alert(1)>": 12},
        title="<script>alert(1)</script>",
    )
    _, html = _render_single(chart)
    assert "<script>alert(1)</script>" not in html
    assert "<img src=x onerror=alert(1)>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_login_secret_is_scrubbed_from_chart_title_subtitle_and_labels() -> (
    None
):
    secret = "s3cr3t-notebook-pw"
    uri = f"https://analyst:{secret}@db.example/shop"
    kernel_values.use_scrubber(uri)
    try:
        chart = Chart()
        chart.bar(
            {f"host-{secret}": 12},
            title=f"Login {secret}",
            subtitle=f"Via {uri}",
        )
        raw, html = _render_single(chart)
    finally:
        kernel_values.use_scrubber(None)

    serialized = json.dumps(raw)
    assert secret not in serialized
    assert secret not in html
    assert "[login hidden]" in serialized
    assert "[login hidden]" in html


@pytest.mark.parametrize(
    "payload",
    [
        {
            "type": "chart",
            "kind": "unknown",
            "columns": {"a": [1]},
            "x": "a",
            "y": "a",
        },
        {
            "type": "chart",
            "kind": "bar",
            "x": "label",
            "y": "value",
            "columns": {"label": ["Mon"], "value": [1]},
            "options": {"__class__": "evil"},
        },
        {
            "type": "chart",
            "kind": "bar",
            "x": "label",
            "y": "value",
            "columns": "not-a-dict",
        },
        {
            "type": "chart",
            "kind": "bar",
            "x": "label",
            "y": "value",
            "columns": {"label": "not-a-list", "value": [1]},
        },
    ],
)
def test_clean_chart_rejects_untrusted_or_malformed_payloads_safely(
    payload: dict[str, Any],
) -> None:
    cleaned = clean_chart(payload, DEFAULT_LIMITS)
    assert cleaned is None or cleaned["type"] == "text"
    if cleaned is not None:
        assert "<script" not in cleaned["text"]
        assert "cannot be drawn" in cleaned["text"]


def test_login_secret_in_color_option_is_scrubbed_and_still_renders() -> None:
    secret = "s3cr3t-color-pw"
    uri = f"https://analyst:{secret}@db.example/shop"
    col_name = f"group-{secret}"
    rows = [
        {"day": "Mon", "revenue": 10, col_name: "North"},
        {"day": "Tue", "revenue": 20, col_name: "South"},
    ]
    kernel_values.use_scrubber(uri)
    try:
        chart = Chart()
        chart.bar(rows, x="day", y="revenue", color=col_name)
        raw, html = _render_single(chart)
    finally:
        kernel_values.use_scrubber(None)

    serialized = json.dumps(raw)
    assert secret not in serialized
    assert secret not in html
    assert "[login hidden]" in raw["options"]["color"]
    assert raw["options"]["color"] in raw["columns"]


def test_chart_handles_dates_objectids_column_mapping_tuples_and_multi_y() -> (
    None
):
    chart = Chart()
    chart.line(
        [
            {"day": dt.date(2026, 1, 1), "revenue": 10},
            {"day": dt.date(2026, 1, 2), "revenue": 20},
        ],
        x="day",
        y="revenue",
        subtitle=None,
        reference=(12, 18),
    )
    raw, html = _render_single(chart)
    assert raw["columns"]["day"] == ["2026-01-01", "2026-01-02"]
    assert raw["options"]["reference"] == [12, 18]
    assert "subtitle" not in raw["options"]
    assert "bc-line" in html

    oid = ObjectId()
    oid_chart = Chart()
    oid_chart.bar([{"item": oid, "revenue": 15}], x="item", y="revenue")
    oid_raw, _ = _render_single(oid_chart)
    assert oid_raw["columns"]["item"] == [str(oid)]

    col_chart = Chart()
    col_chart.bar(
        {"day": ["Mon", "Tue"], "rev": [10, 20], "cost": [5, 8]},
        x="day",
        y=["rev", "cost"],
    )
    col_raw, col_html = _render_single(col_chart)
    assert col_raw["y"] == ["rev", "cost"]
    assert "bc-bar" in col_html


def test_chart_refuses_unserializable_model_missing_numeric_col_and_bad_hist_input() -> (
    None
):
    class FailingRow(BaseModel):
        day: str = "Mon"
        revenue: float = 10.0

        @field_serializer("revenue")
        def fail(self, value: float) -> float:
            raise ValueError("cannot serialize")

    chart = Chart()
    with pytest.raises(
        ChartError, match="could not be turned into chart data"
    ) as bad_row:
        chart.bar([FailingRow()])
    assert "plain dicts" in (bad_row.value.beanie_hint or "")

    with pytest.raises(ChartError, match="say which fields") as no_num:
        chart.bar([{"day": "Mon", "label": "text"}])
    assert "x='a', y='b'" in (no_num.value.beanie_hint or "")

    with pytest.raises(ChartError, match="not a str") as str_hist:
        chart.hist("123")
    assert "chart.hist" in (str_hist.value.beanie_hint or "")

    with pytest.raises(ChartError, match="not a int") as int_hist:
        chart.hist(42)
    assert "chart.hist" in (int_hist.value.beanie_hint or "")


def test_drawn_clean_chart_and_ipynb_export_cover_edge_branches() -> None:
    with pytest.raises(ChartError, match="requires a y column") as no_y:
        drawn("bar", {"label": ["a"], "value": [1]}, "label", None, {})
    assert "column name" in (no_y.value.beanie_hint or "")

    assert (
        clean_chart(
            {
                "kind": "bar",
                "x": "label",
                "y": 123,
                "columns": {"label": ["a"], "value": [1]},
            },
            DEFAULT_LIMITS,
        )
        is None
    )
    assert (
        clean_chart(
            {
                "kind": "bar",
                "x": "label",
                "y": "value",
                "columns": {"label": ["a"], "value": [1]},
                "options": "not-a-dict",
            },
            DEFAULT_LIMITS,
        )
        is None
    )
    bad_width = clean_chart(
        {
            "kind": "bar",
            "x": "label",
            "y": "value",
            "columns": {"label": ["a"], "value": [1]},
            "options": {"width": "bad"},
        },
        DEFAULT_LIMITS,
    )
    assert bad_width is not None
    assert bad_width["type"] == "text"
    assert "cannot be drawn" in bad_width["text"]

    hist_out = {
        "type": "chart",
        "kind": "hist",
        "x": "value",
        "columns": {"value": [1, 2, 3]},
        "options": {"bins": 2, "title": "Dist"},
    }
    exported = _ipynb_output(hist_out, 1)
    assert exported is not None
    assert exported["data"][CHART_MIME]["kind"] == "hist"
    assert "y" not in exported["data"][CHART_MIME]
    assert "1, 2, 3" in "".join(exported["data"]["text/plain"])


def test_cells_describe_and_values_rows_of_cover_edge_types() -> None:
    class CustomValue:
        def __str__(self) -> str:
            return "custom-val"

    assert describe(CustomValue()).kind == "neutral"
    assert describe(dt.date(2026, 1, 2)).text == "2026-01-02"
    assert (
        describe(dt.datetime(2026, 1, 2, 3, 4, 5)).text
        == "2026-01-02 03:04:05"
    )
    assert describe(Binary(b"abc")).text == "3 bytes"
    assert describe(DBRef("orders", ObjectId())).kind == "id"
    assert describe(Decimal128("12.34"), table=False).text == "12.34"
    assert describe([1, 2]).text == "[2]"
    assert describe({"k": 1}).text == "{…} 1 keys"
    assert describe(True).text == "true"
    assert describe(None).text == "null"

    assert kernel_values.rows_of([]) is None
    assert kernel_values.outputs_for([]) == [{"type": "text", "text": "[]"}]

    class EmptyPandasFrame:
        __module__ = "pandas.core.frame"

        def head(self, limit: int) -> EmptyPandasFrame:
            return self

        def to_dict(self, orient: str) -> list[dict[str, Any]]:
            return []

        def __len__(self) -> int:
            return 0

        def __repr__(self) -> str:
            return "EmptyPandasFrame()"

    assert kernel_values.outputs_for(EmptyPandasFrame()) == [
        {"type": "text", "text": "EmptyPandasFrame()"}
    ]

    kernel_values.use_scrubber("https://analyst:pw-secret-cut@db.example/shop")
    try:
        assert "pw-secret-cut" not in kernel_values.cut(
            "msg pw-secret-cut", 50
        )
        assert "pw-secret-cut" not in kernel_values.cut_inline(
            "msg pw-secret-cut", 50
        )
    finally:
        kernel_values.use_scrubber(None)

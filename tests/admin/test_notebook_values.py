"""Unit tests for notebook cell value rendering, streams, charts, compilation, and text cuts."""

from __future__ import annotations

import json
import types
from typing import Any

import pytest
from pydantic import BaseModel, field_serializer

from beanie.exceptions import ChartError
from beanie.notebook._kernel import values as kernel_values
from beanie.notebook._kernel.cell import Stream, compile_cell, failure
from beanie.notebook._kernel.chart import Chart
from beanie.notebook._kernel.values import cut, cut_inline, outputs_for
from beanie.notebook._limits import LIMITS
from beanie.platform.admin._notebooks import (
    Notebooks,
    clean_cell,
    clean_error,
    clean_outputs,
)
from tests.support.database import server_dsn

MAX_ROWS = LIMITS.max_rows
MAX_TEXT = LIMITS.max_text

pytestmark = pytest.mark.unit


class Coordinate(BaseModel):
    lat: int
    lon: int


# ----------------------------------------------------------------- values


def test_nothing_is_shown_for_none() -> None:
    assert outputs_for(None) == []


def test_a_list_of_mappings_is_a_table() -> None:
    [table] = outputs_for([{"a": 1, "b": "x"}, {"a": 2, "c": True}])
    assert table["type"] == "table"
    assert table["columns"] == ["a", "b", "c"]
    assert [c["text"] for c in table["rows"][0]] == ["1", "x", "null"]
    assert [c["text"] for c in table["rows"][1]] == ["2", "null", "true"]


def test_a_model_is_a_table_of_one_row_and_a_list_of_models_of_many() -> None:
    [one] = outputs_for(Coordinate(lat=1, lon=2))
    assert one["columns"] == ["lat", "lon"]
    assert len(one["rows"]) == 1
    [many] = outputs_for([Coordinate(lat=1, lon=2), Coordinate(lat=3, lon=4)])
    assert len(many["rows"]) == 2


def test_a_table_says_what_it_was_made_from() -> None:
    [one] = outputs_for(Coordinate(lat=1, lon=2))
    assert one["source"] == "Coordinate"
    [many] = outputs_for([Coordinate(lat=1, lon=2), Coordinate(lat=3, lon=4)])
    assert many["source"] == "list[Coordinate]"
    [plain] = outputs_for([{"a": 1}])
    assert plain["source"] == "list[dict]"


def test_a_table_is_cut_and_says_so() -> None:
    [table] = outputs_for([{"n": i} for i in range(MAX_ROWS + 5)])
    assert len(table["rows"]) == MAX_ROWS
    assert table["truncated"] is True
    assert table["total"] == MAX_ROWS + 5


def test_a_mixed_list_is_text_not_a_table() -> None:
    [shown] = outputs_for([1, {"a": 1}])
    assert shown == {"type": "text", "text": "[1, {'a': 1}]"}


def test_a_value_with_a_broken_repr_does_not_break_the_cell() -> None:
    class BrokenRepr:
        def __repr__(self) -> str:
            raise RuntimeError("no")

    [shown] = outputs_for(BrokenRepr())
    assert "repr failed" in shown["text"]


def test_a_model_that_cannot_dump_is_shown_with_its_repr() -> None:
    class FailingSerializerRecord(BaseModel):
        amount: int = 1

        @field_serializer("amount")
        def refuse(self, value: int) -> int:
            raise ValueError("no")

    for value in (FailingSerializerRecord(), [FailingSerializerRecord()]):
        shown = outputs_for(value)
        assert [o["type"] for o in shown] == ["text"]
        assert "FailingSerializerRecord" in shown[0]["text"]


def test_the_output_is_plain_json() -> None:
    shown = outputs_for([{"a": {"b": 1}, "c": [1, 2]}])
    assert json.loads(json.dumps(shown)) == shown


def test_stream_joins_writes_of_one_kind_and_keeps_the_order() -> None:
    sink: list[dict[str, Any]] = []
    out, err = Stream("stdout", sink, 100), Stream("stderr", sink, 100)
    out.write("a")
    out.write("b")
    err.write("c")
    out.write("d")
    assert [(o["name"], o["text"]) for o in sink] == [
        ("stdout", "ab"),
        ("stderr", "c"),
        ("stdout", "d"),
    ]


def test_stream_stops_at_its_limit() -> None:
    sink: list[dict[str, Any]] = []
    out = Stream("stdout", sink, 10)
    out.write("x" * 50)
    out.write("more")
    assert len(sink) == 1
    assert sink[0]["text"].startswith("x" * 10)
    assert "cut" in sink[0]["text"]


def test_an_empty_write_adds_nothing() -> None:
    sink: list[dict[str, Any]] = []
    stream = Stream("stdout", sink, 100)
    assert stream.write("") == 0
    assert sink == []


def test_chart_adds_data_to_the_sink_and_never_markup() -> None:
    chart = Chart()
    chart.bar({"<b>x</b>": 2}, title="<script>")
    chart.line([1, 2, 3])
    chart.hist([1, 1, 2, 9], bins=2)
    kinds = [c["kind"] for c in chart.sink]
    assert kinds == ["bar", "line", "hist"]
    assert chart.sink[0]["columns"] == {"label": ["<b>x</b>"], "value": [2]}
    assert chart.sink[2]["columns"] == {"value": [1, 1, 2, 9]}
    assert chart.sink[2]["options"]["bins"] == 2


@pytest.mark.parametrize(
    "bins,expected_text",
    [
        (0, "1 to 200"),
        (201, "1 to 200"),
        (True, "whole number"),
        (2.5, "whole number"),
    ],
)
def test_hist_checks_bins(bins: Any, expected_text: str) -> None:
    with pytest.raises(ChartError, match=expected_text) as caught:
        Chart().hist([1, 2], bins=bins)
    assert caught.value.beanie_hint


def test_compile_splits_the_last_expression() -> None:
    assert compile_cell("x = 1\nx + 1")[1] is not None
    assert compile_cell("x = 1")[1] is None


def test_compile_allows_top_level_await() -> None:
    body, tail = compile_cell("import asyncio\nawait asyncio.sleep(0)")
    assert isinstance(body, types.CodeType)
    assert isinstance(tail, types.CodeType)
    assert tail.co_flags & 0x80
    stmt_body, stmt_tail = compile_cell(
        "import asyncio\nx = await asyncio.sleep(0)"
    )
    assert isinstance(stmt_body, types.CodeType)
    assert stmt_body.co_flags & 0x80
    assert stmt_tail is None


def test_a_failure_shows_the_cell_and_not_the_runner() -> None:
    try:
        exec(compile("1 / 0", "<cell>", "exec"))
    except ZeroDivisionError as error:
        shown = failure(error)
    assert shown["name"] == "ZeroDivisionError"
    assert "<cell>" in shown["trace"]
    assert "notebook_runner" not in shown["trace"]


def test_a_syntax_error_is_reported_without_a_trace_of_the_runner() -> None:
    try:
        compile_cell("def (")
    except SyntaxError as error:
        shown = failure(error)
    assert shown["name"] == "SyntaxError"


# ------------------------------------------------------------------- cuts


def test_a_short_text_is_not_marked() -> None:
    assert cut("short", 10) == "short"
    assert cut_inline("short", 10) == "short"


def test_a_cut_text_says_what_was_shown_and_the_limit() -> None:
    shown = cut("x" * 142, 20)
    assert shown.startswith("x" * 20)
    assert shown.endswith("[text shown 20 of 142 characters (limit 20)]")
    assert not shown.endswith("...")


def test_an_inline_cut_says_how_long_the_text_was() -> None:
    shown = cut_inline("y" * 150, 100)
    assert shown.startswith("y" * 100)
    assert shown.endswith("[cut, 150 characters]")


def test_the_value_shown_as_text_says_the_limit() -> None:
    value = "z" * (MAX_TEXT + 500)
    text = outputs_for(value)[0]["text"]
    total = len(repr(value))
    assert f"[text shown {MAX_TEXT} of {total} characters" in text
    assert f"(limit {MAX_TEXT})]" in text


def test_a_stream_over_its_limit_says_the_limit() -> None:
    sink: list[dict[str, Any]] = []
    stream = Stream("stdout", sink, 10)
    stream.write("x" * 50)
    assert "more output was cut" in sink[0]["text"]
    assert "limit 10 characters" in sink[0]["text"]


def test_a_long_error_message_and_trace_are_marked() -> None:
    raw = {"name": "E", "message": "m" * 700, "trace": "t" * (MAX_TEXT + 9)}
    got = clean_error(raw, LIMITS)
    assert "[text shown 500 of 700 characters (limit 500)]" in got["message"]
    assert f"(limit {MAX_TEXT})]" in got["trace"]


def test_the_error_of_a_cell_is_marked_when_it_is_cut() -> None:
    try:
        raise ValueError("v" * 900)
    except ValueError as error:
        got = failure(error)
    assert "[text shown 500 of 900 characters (limit 500)]" in got["message"]


def test_a_value_of_a_table_cell_over_its_limit_is_marked() -> None:
    got = clean_cell(
        {"kind": "string", "text": "c" * 1500, "full": ""}, LIMITS
    )
    assert got["text"].endswith("[cut, 1500 characters]")


def test_a_title_over_the_limit_of_a_notebook_is_marked() -> None:
    book = Notebooks(server_dsn(), None, []).create("me", "T" * 90)
    assert book.title.endswith("[cut, 90 characters]")


@pytest.mark.parametrize(
    "shown",
    [
        cut("x" * 50, 5),
        cut_inline("x" * 50, 5),
    ],
)
def test_no_cut_ends_in_a_bare_ellipsis(shown: str) -> None:
    assert not shown.endswith("...")


def test_the_name_of_an_error_over_its_limit_is_marked() -> None:
    got = clean_error({"name": "N" * 150, "message": "", "trace": ""}, LIMITS)
    assert got["name"].endswith("[cut, 150 characters]")


def test_a_text_that_is_marked_already_is_not_cut_again() -> None:
    once = cut("x" * 100, 10)
    assert cut(once, 10) == once
    inline = cut_inline("y" * 100, 10)
    assert cut_inline(inline, 10) == inline


def test_a_trace_cut_in_the_process_keeps_its_size_in_the_panel() -> None:
    sent = {
        "name": "E",
        "message": "m",
        "trace": kernel_values.cut("t" * 30_000, MAX_TEXT),
    }
    got = clean_error(sent, LIMITS)
    assert got["trace"] == sent["trace"]
    assert "of 30000 characters" in got["trace"]


def test_a_message_cut_in_the_process_keeps_its_size_in_the_panel() -> None:
    sent = {"name": "E", "message": kernel_values.cut("m" * 900, 500)}
    assert clean_error(sent, LIMITS)["message"] == sent["message"]


def test_a_text_output_cut_in_the_process_keeps_its_size_in_the_panel() -> (
    None
):
    sent = kernel_values.outputs_for("z" * 30_000)
    got = clean_outputs(sent, LIMITS)
    assert got[0]["text"] == sent[0]["text"]
    assert "of 30002 characters" in got[0]["text"]


def test_a_table_value_cut_in_the_process_keeps_its_size_in_the_panel() -> (
    None
):
    table = kernel_values.table_for([{"a": "c" * 5000}], total=1)
    assert table is not None
    cell = table["rows"][0][0]
    got = clean_cell(cell, LIMITS)
    assert got is not None
    assert got["text"] == cell["text"]
    assert got["full"] == cell["full"]
    assert got["full"].endswith("[cut, 5000 characters]")


def test_a_marked_text_cut_again_at_a_smaller_limit_keeps_the_first_size() -> (
    None
):
    first = cut("x" * 30_000, 20_000)
    again = cut(first, 2_000)
    assert again.startswith("x" * 2_000)
    assert again.endswith("[text shown 2000 of 30000 characters (limit 2000)]")
    inline = cut_inline(cut_inline("y" * 500, 100), 50)
    assert inline.startswith("y" * 50)
    assert inline.endswith("[cut, 500 characters]")


def test_a_marked_text_whose_shown_part_fits_a_larger_limit_is_kept_whole() -> (
    None
):
    first = cut("x" * 100, 10)
    assert cut(first, 12) == first
    inline = cut_inline("y" * 100, 10)
    assert cut_inline(inline, 12) == inline


@pytest.mark.parametrize("size", [1, 10, 99, 100, 101, 20_000])
def test_a_text_is_cut_to_the_size_and_says_what_it_was(size: int) -> None:
    text = "x" * 20_001
    shown = cut(text, size)
    assert shown.startswith("x" * size + "\n[text shown ")
    assert f"of 20001 characters (limit {size})]" in shown


@pytest.mark.parametrize(
    "text",
    ["", "short", "é" * 40, "日本語" * 20, ("line\n") * 50],
)
def test_a_text_at_the_limit_or_under_is_not_marked(text: str) -> None:
    assert cut(text, len(text) + 1) == text
    assert cut_inline(text, len(text)) == text


def test_a_text_cut_at_the_edge_of_the_limit() -> None:
    assert cut("a" * 100, 100) == "a" * 100
    assert cut("a" * 101, 100).startswith("a" * 100 + "\n[text shown")
    assert cut_inline("a" * 101, 100) == "a" * 100 + " [cut, 101 characters]"


def test_the_note_of_a_stream_names_the_limit_and_the_unit() -> None:
    cut_note = kernel_values.cut_note
    assert cut_note(7, "bytes") == "\n[more output was cut: limit 7 bytes]\n"
    assert cut_note(0, "bytes") == "\n[more output was cut: limit 0 bytes]\n"
    assert cut_note(5) == "\n[more output was cut: limit 5 characters]\n"

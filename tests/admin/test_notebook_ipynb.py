"""Unit tests for .ipynb import, export, closed output MIME allowlist, and setup cell handling."""

from __future__ import annotations

import base64
import gzip
import json
from typing import Any

import pytest

from beanie.exceptions import NotebookError
from beanie.exceptions._error_code import code_of
from beanie.notebook._limits import LIMITS, NotebookLimits
from beanie.platform.admin._notebook_ipynb import (
    CHART_MIME,
    TABLE_MIME,
    read_ipynb,
)
from beanie.platform.admin._notebooks import (
    Notebook,
    Notebooks,
    to_ipynb,
)
from tests.support.database import server_dsn

pytestmark = pytest.mark.unit

DROPPED_NOTE = "output removed: the type is not supported"

PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwAD"
    "hgGAWjR9awAAAABJRU5ErkJggg=="
)
SIGNATURE = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])
HEAD = SIGNATURE + bytes(4) + b"IHDR"

FOREIGN = [
    "text/html",
    "application/javascript",
    "image/svg+xml",
    "application/json",
    "text/markdown",
    "text/latex",
    "application/vnd.jupyter.widget-view+json",
    "video/mp4",
    "text/x-unknown",
]

SETUP_LINES = [
    "# Set up the notebook. BEANIE_NOTEBOOK_URI is the address of the database;\n",
    "# BEANIE_NOTEBOOK_MODELS names the modules with your models (comma separated).\n",
    "from beanie.notebook import setup\n",
    "\n",
    "nb = await setup()\n",
    "client, db, chart = nb.client, nb.db, nb.chart",
]


def _book_of(
    *cells: Any, metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": metadata or {},
        "cells": list(cells),
    }


def _code(
    source: str | list[str] = "1",
    outputs: Any = (),
    **extra: Any,
) -> dict[str, Any]:
    return {
        "cell_type": "code",
        "id": extra.pop("id", "a"),
        "execution_count": extra.pop("execution_count", None),
        "metadata": extra.pop("metadata", {}),
        "source": source,
        "outputs": list(outputs),
        **extra,
    }


def _result(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "output_type": "execute_result",
        "execution_count": 1,
        "metadata": {},
        "data": data,
    }


def _read(data: dict[str, Any]) -> Any:
    return read_ipynb(json.dumps(data), LIMITS)


def _make_book() -> Notebook:
    book = Notebooks(server_dsn(), None, []).create("me", "Sales")
    book.cells[0].code = "df"
    book.cells[0].outputs = [
        {"type": "text", "text": "42"},
        {
            "type": "table",
            "columns": ["a"],
            "rows": [[{"kind": "int", "text": "1", "full": "1"}]],
            "total": 1,
            "truncated": False,
            "source": "",
        },
        {
            "type": "chart",
            "kind": "bar",
            "x": "label",
            "y": "value",
            "columns": {"label": ["x", "y"], "value": [1.0, 2.0]},
            "options": {"title": "t"},
        },
    ]
    return book


def _code_cells(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in data["cells"] if c["cell_type"] == "code"]


def _exported_code_cell(book: Notebook) -> dict[str, Any]:
    return _code_cells(to_ipynb(book))[1]


# ------------------------------------------------------------------ cells


def test_a_small_file_is_read_into_cells() -> None:
    got = _read(
        _book_of(
            _code("print(1)", id="one"),
            {
                "cell_type": "markdown",
                "id": "two",
                "metadata": {},
                "source": ["# Title\n", "text"],
            },
        )
    )
    assert [(c.id, c.kind, c.code) for c in got.cells] == [
        ("one", "code", "print(1)"),
        ("two", "text", "# Title\ntext"),
    ]


def test_the_source_may_be_a_string_or_a_list_of_lines() -> None:
    got = _read(
        _book_of(_code(["a = 1\n", "b = 2"], id="x"), _code("c", id="y"))
    )
    assert [c.code for c in got.cells] == ["a = 1\nb = 2", "c"]


def test_a_raw_cell_becomes_a_text_cell_and_is_reported() -> None:
    got = _read(
        _book_of(
            {
                "cell_type": "raw",
                "id": "r",
                "metadata": {},
                "source": "plain",
            }
        )
    )
    assert [(c.kind, c.code) for c in got.cells] == [("text", "plain")]
    assert got.report.raw_cells == 1


def test_cells_without_an_id_or_with_a_repeated_id_get_new_ones() -> None:
    first = _code("1", id="same")
    second = _code("2", id="same")
    third = _code("3")
    del third["id"]
    got = _read(_book_of(first, second, third))
    ids = [c.id for c in got.cells]
    assert ids[0] == "same"
    assert len(set(ids)) == 3
    assert got.report.ids_made == 2


def test_the_title_comes_from_the_beanie_metadata() -> None:
    got = _read(
        _book_of(
            _code(),
            metadata={"beanie": {"format_version": 1, "title": "Sales"}},
        )
    )
    assert got.title == "Sales"


def test_a_file_without_a_title_is_called_imported() -> None:
    assert _read(_book_of(_code())).title == "Imported notebook"


# --------------------------------------------------------------- outputs


def test_a_stream_is_kept_with_its_name() -> None:
    out = {"output_type": "stream", "name": "stderr", "text": ["warn\n"]}
    got = _read(_book_of(_code(outputs=[out])))
    assert got.cells[0].outputs == [
        {"type": "stream", "name": "stderr", "text": "warn\n"}
    ]


def test_text_plain_is_kept_as_text() -> None:
    got = _read(_book_of(_code(outputs=[_result({"text/plain": ["42"]})])))
    assert got.cells[0].outputs == [{"type": "text", "text": "42"}]


def test_our_table_and_chart_are_kept() -> None:
    table = {
        "columns": ["a"],
        "rows": [[{"kind": "int", "text": "1", "full": "1"}]],
        "total": 1,
        "truncated": False,
        "source": "",
    }
    chart = {
        "kind": "bar",
        "x": "label",
        "y": "value",
        "columns": {"label": ["x", "y"], "value": [1.0, 2.0]},
        "options": {"title": "t"},
    }
    got = _read(
        _book_of(
            _code(
                outputs=[
                    _result({TABLE_MIME: table, "text/plain": "a\n1"}),
                    _result({CHART_MIME: chart, "text/plain": "chart"}),
                ]
            )
        )
    )
    kinds = [o["type"] for o in got.cells[0].outputs]
    assert kinds == ["table", "chart"]
    assert got.cells[0].outputs[0]["columns"] == ["a"]
    assert got.cells[0].outputs[1]["columns"]["value"] == [1.0, 2.0]


def test_an_error_output_becomes_the_error_of_the_cell() -> None:
    err = {
        "output_type": "error",
        "ename": "ZeroDivisionError",
        "evalue": "division by zero",
        "traceback": ["Traceback", "boom"],
    }
    got = _read(_book_of(_code(outputs=[err])))
    assert got.cells[0].error == {
        "name": "ZeroDivisionError",
        "message": "division by zero",
        "trace": "Traceback\nboom",
    }


@pytest.mark.parametrize("mime", FOREIGN)
def test_a_foreign_kind_alone_is_dropped_with_a_note(mime: str) -> None:
    body = "<script>alert(1)</script><b>x</b>"
    got = _read(_book_of(_code(outputs=[_result({mime: body})])))
    assert got.cells[0].outputs == [{"type": "text", "text": DROPPED_NOTE}]
    assert mime in got.report.dropped
    assert "<script>" not in json.dumps([c.outputs for c in got.cells])


def test_a_foreign_kind_next_to_text_plain_is_dropped_and_text_is_kept() -> (
    None
):
    data = {"text/plain": "<b>x</b>", "text/html": "<b>x</b>"}
    got = _read(_book_of(_code(outputs=[_result(data)])))
    assert got.cells[0].outputs == [{"type": "text", "text": "<b>x</b>"}]
    assert got.report.dropped == {"text/html": 1}


def test_the_report_counts_each_dropped_kind() -> None:
    got = _read(
        _book_of(
            _code(
                outputs=[
                    _result({"text/html": "a"}),
                    _result({"text/html": "b"}),
                    _result({"application/javascript": "c"}),
                ]
            )
        )
    )
    assert got.report.dropped == {
        "text/html": 2,
        "application/javascript": 1,
    }


def test_an_image_png_is_kept_in_the_cell_as_it_came() -> None:
    got = _read(_book_of(_code(outputs=[_result({"image/png": PNG})])))
    assert got.cells[0].outputs == [
        {"type": "image", "mime": "image/png", "data": PNG}
    ]
    assert got.report.dropped == {}


def test_an_image_whose_text_comes_in_lines_is_joined() -> None:
    lines = [PNG[:20] + "\n", PNG[20:]]
    got = _read(_book_of(_code(outputs=[_result({"image/png": lines})])))
    assert got.cells[0].outputs[0]["data"] == PNG[:20] + PNG[20:]


def test_an_image_next_to_text_plain_is_kept_and_the_text_is_not() -> None:
    data = {"image/png": PNG, "text/plain": "<Figure size 640x480>"}
    got = _read(_book_of(_code(outputs=[_result(data)])))
    assert [o["type"] for o in got.cells[0].outputs] == ["image"]
    assert got.report.dropped == {}


@pytest.mark.parametrize(
    "bad",
    [
        "not base64 !!",
        "aGVsbG8=",
        "",
        5,
        base64.b64encode(SIGNATURE).decode(),
        base64.b64encode(SIGNATURE + bytes(16)).decode(),
        base64.b64encode(SIGNATURE + bytes(4) + b"IDAT" + bytes(9)).decode(),
        base64.b64encode(SIGNATURE + bytes(4) + b"IHDX" + bytes(9)).decode(),
    ],
    ids=[
        "not-base64",
        "not-a-png",
        "empty",
        "not-text",
        "signature-only",
        "signature-without-ihdr",
        "first-chunk-is-not-ihdr",
        "first-chunk-is-ihdx",
    ],
)
def test_an_image_that_is_not_a_valid_png_is_removed_with_a_note(
    bad: Any,
) -> None:
    got = _read(_book_of(_code(outputs=[_result({"image/png": bad})])))
    assert got.cells[0].outputs == [
        {"type": "text", "text": "output removed: the picture is not valid"}
    ]
    assert got.report.dropped == {"image/png": 1}


def test_a_picture_with_foreign_characters_inside_is_not_taken_for_valid() -> (
    None
):
    spoiled = PNG[:12] + "!!<script>" + PNG[12:]
    got = _read(_book_of(_code(outputs=[_result({"image/png": spoiled})])))
    assert got.cells[0].outputs == [
        {"type": "text", "text": "output removed: the picture is not valid"}
    ]


def test_foreign_characters_after_the_header_are_not_taken_for_valid() -> None:
    body = base64.b64encode(SIGNATURE + bytes(4) + b"IHDR" + bytes(12))
    spoiled = body.decode() + "!!"
    got = _read(_book_of(_code(outputs=[_result({"image/png": spoiled})])))
    assert got.cells[0].outputs == [
        {"type": "text", "text": "output removed: the picture is not valid"}
    ]
    assert got.report.dropped == {"image/png": 1}


@pytest.mark.parametrize(
    "first",
    [
        bytes([0x88]) + b"PNG" + bytes([13, 10, 26, 10]),
        b"XPNG" + bytes([13, 10, 26, 10]),
    ],
    ids=["first-byte", "name"],
)
def test_a_wrong_signature_with_the_right_header_is_not_a_picture(
    first: bytes,
) -> None:
    body = base64.b64encode(first + bytes(4) + b"IHDR" + bytes(9)).decode()
    got = _read(_book_of(_code(outputs=[_result({"image/png": body})])))
    assert got.cells[0].outputs == [
        {"type": "text", "text": "output removed: the picture is not valid"}
    ]
    assert got.report.dropped == {"image/png": 1}


def test_a_picture_that_does_not_fit_the_output_limit_is_removed_whole() -> (
    None
):
    big = base64.b64encode(HEAD + bytes(LIMITS.max_cell_output)).decode()
    got = _read(_book_of(_code(outputs=[_result({"image/png": big})])))
    note = got.cells[0].outputs[0]["text"]
    assert note.startswith("output removed: the picture does not fit")
    assert str(LIMITS.max_cell_output) in note
    assert got.report.dropped == {"image/png": 1}


def test_a_picture_uses_the_output_limit_of_the_cell() -> None:
    body = base64.b64encode(HEAD + bytes(590_000)).decode()
    got = _read(
        _book_of(
            _code(
                outputs=[
                    _result({"image/png": body}),
                    _result({"text/plain": "t" * LIMITS.max_cell_output}),
                ]
            )
        )
    )
    assert got.cells[0].outputs[0]["type"] == "image"
    left = LIMITS.max_cell_output - len(body)
    assert (
        f"[text shown {left} of {LIMITS.max_cell_output} characters"
        in got.cells[0].outputs[1]["text"]
    )


def test_an_image_is_exported_as_image_png_and_read_again() -> None:
    book = _make_book()
    book.cells[0].outputs.append(
        {"type": "image", "mime": "image/png", "data": PNG}
    )
    out = _exported_code_cell(book)["outputs"][-1]
    assert out["data"]["image/png"] == PNG
    assert "text/html" not in out["data"]
    got = read_ipynb(json.dumps(to_ipynb(book)), LIMITS)
    code_cell = [c for c in got.cells if c.kind == "code"][0]
    assert code_cell.outputs[-1] == {
        "type": "image",
        "mime": "image/png",
        "data": PNG,
    }


# -------------------------------------------------------------- ceilings


def test_text_over_the_limit_of_a_cell_is_cut_and_signed() -> None:
    big = "x" * (LIMITS.max_cell_output + 500)
    got = _read(_book_of(_code(outputs=[_result({"text/plain": big})])))
    text = got.cells[0].outputs[0]["text"]
    assert text.endswith(
        f"[text shown {LIMITS.max_cell_output} of {len(big)} characters "
        f"(limit {LIMITS.max_cell_output}, max_cell_output)]"
    )
    assert got.report.truncated == 1


def test_an_output_after_the_limit_is_removed_and_says_so() -> None:
    big = "x" * LIMITS.max_cell_output
    got = _read(
        _book_of(
            _code(
                outputs=[
                    _result({"text/plain": big}),
                    _result({"text/plain": "late"}),
                ]
            )
        )
    )
    assert got.cells[0].outputs[-1]["text"].startswith("output removed: ")
    assert str(LIMITS.max_cell_output) in got.cells[0].outputs[-1]["text"]


def test_a_file_over_the_compressed_limit_is_refused() -> None:
    noise = bytes(range(256)) * 1024
    cells = [
        _code(
            "1",
            id=f"c{i}",
            outputs=[_result({"text/plain": noise.hex()})],
        )
        for i in range(2)
    ]
    raw = json.dumps(_book_of(*cells)).encode()
    assert len(gzip.compress(raw)) < LIMITS.max_file_compressed
    with pytest.raises(NotebookError, match="file"):
        read_ipynb(raw, NotebookLimits(max_file_compressed=1000))


def test_more_cells_than_the_limit_are_refused_not_dropped() -> None:
    cells = [_code(f"{i}", id=f"c{i}") for i in range(LIMITS.max_cells + 1)]
    with pytest.raises(
        NotebookError, match=f"at most {LIMITS.max_cells} cells"
    ):
        _read(_book_of(*cells))


def test_code_over_the_limit_is_refused_not_cut() -> None:
    with pytest.raises(NotebookError, match="characters"):
        _read(_book_of(_code("x" * (LIMITS.max_code + 1))))


# ------------------------------------------------------------ validation


@pytest.mark.parametrize(
    "raw,expected_text",
    [
        ("not json", "not JSON"),
        ("[]", "not a notebook of format 4"),
        ("{}", "not a notebook of format 4"),
        (
            json.dumps({"nbformat": 3, "cells": []}),
            "not a notebook of format 4",
        ),
    ],
)
def test_a_file_that_is_not_a_notebook_of_format_4_is_refused(
    raw: str, expected_text: str
) -> None:
    with pytest.raises(NotebookError, match=expected_text) as caught:
        read_ipynb(raw, LIMITS)
    assert caught.value.beanie_code == "format"
    assert caught.value.beanie_hint


def test_an_older_minor_version_is_read() -> None:
    data = _book_of(_code())
    data["nbformat_minor"] = 2
    got = _read(data)
    assert [(c.id, c.kind, c.code) for c in got.cells] == [("a", "code", "1")]


def test_unknown_metadata_of_the_file_and_the_cells_is_kept() -> None:
    data = _book_of(
        _code(metadata={"tags": ["x"], "beanie": {"status": "ok"}}),
        metadata={"language_info": {"name": "python"}, "colab": {"a": 1}},
    )
    got = _read(data)
    assert got.metadata["colab"] == {"a": 1}
    assert got.cells[0].metadata["tags"] == ["x"]


# ------------------------------------------------------ export & roundtrip


def test_the_export_writes_our_table_and_chart_kinds_not_html() -> None:
    outputs = _exported_code_cell(_make_book())["outputs"]
    table, chart = outputs[1]["data"], outputs[2]["data"]
    assert TABLE_MIME in table
    assert CHART_MIME in chart
    assert "text/plain" in table
    assert "text/plain" in chart
    for data in (table, chart):
        assert "text/html" not in data


def test_the_export_holds_the_format_version_and_the_title() -> None:
    meta = to_ipynb(_make_book())["metadata"]
    assert meta["beanie"] == {"format_version": 1, "title": "Sales"}
    assert meta["kernelspec"]["name"] == "python3"


def test_the_round_trip_keeps_the_cells_and_the_outputs() -> None:
    book = _make_book()
    first = to_ipynb(book)
    got = read_ipynb(json.dumps(first), LIMITS)
    assert got.title == "Sales"
    code_cell = [c for c in got.cells if c.kind == "code"][0]
    assert code_cell.code == "df"
    assert [o["type"] for o in code_cell.outputs] == [
        "text",
        "table",
        "chart",
    ]
    assert got.report.dropped == {}


def test_the_round_trip_does_not_pile_up_cells_or_notes() -> None:
    notebooks = Notebooks(server_dsn(), None, [])
    one = notebooks.import_ipynb("me", json.dumps(to_ipynb(_make_book())))
    two = notebooks.import_ipynb("me", json.dumps(to_ipynb(one[0])))
    assert to_ipynb(two[0])["cells"] == to_ipynb(one[0])["cells"]
    assert len(one[0].cells) == len(two[0].cells)


def test_unknown_metadata_survives_import_and_export() -> None:
    data = _book_of(
        _code(metadata={"tags": ["x"]}),
        metadata={"colab": {"a": 1}},
    )
    notebooks = Notebooks(server_dsn(), None, [])
    book, _ = notebooks.import_ipynb("me", json.dumps(data))
    back = to_ipynb(book)
    assert back["metadata"]["colab"] == {"a": 1}
    assert _code_cells(back)[1]["metadata"]["tags"] == ["x"]


def test_an_import_makes_a_notebook_of_the_owner() -> None:
    notebooks = Notebooks(server_dsn(), None, [])
    book, report = notebooks.import_ipynb(
        "me",
        json.dumps(
            _book_of(_code("1"), metadata={"beanie": {"title": "Sales"}})
        ),
    )
    assert book.owner == "me"
    assert book.title == "Sales"
    assert report.cells == 1


def test_an_import_counts_against_the_notebooks_of_a_person() -> None:
    notebooks = Notebooks(server_dsn(), None, [])
    for _ in range(LIMITS.max_notebooks):
        notebooks.import_ipynb("me", json.dumps(_book_of(_code())))
    with pytest.raises(
        NotebookError, match=f"{LIMITS.max_notebooks} notebooks"
    ):
        notebooks.import_ipynb("me", json.dumps(_book_of(_code())))


def test_an_import_obeys_the_limits_it_is_given() -> None:
    small = NotebookLimits(max_cells=2, max_code=5)
    notebooks = Notebooks(server_dsn(), None, [], limits=small)
    three = _book_of(
        _code("1", id="a"), _code("2", id="b"), _code("3", id="c")
    )
    with pytest.raises(NotebookError, match="at most 2 cells"):
        notebooks.import_ipynb("me", json.dumps(three))
    long = _book_of(_code("123456"))
    with pytest.raises(NotebookError, match="at most 5 characters"):
        notebooks.import_ipynb("me", json.dumps(long))
    fits = _book_of(_code("12345"))
    book, _ = notebooks.import_ipynb("me", json.dumps(fits))
    assert book.cells[0].code == "12345"


# ----------------------------------------------------------- report counts


def test_an_output_of_an_unknown_kind_is_dropped_counted_and_noted() -> None:
    odd = {"output_type": "mystery", "data": "x"}
    got = _read(_book_of(_code("1", [odd])))
    assert got.report.dropped == {"output_type:mystery": 1}
    assert got.cells[0].outputs == [{"type": "text", "text": DROPPED_NOTE}]


def test_a_second_error_output_replaces_the_first_and_is_counted() -> None:
    def err(name: str) -> dict[str, Any]:
        return {
            "output_type": "error",
            "ename": name,
            "evalue": "x",
            "traceback": ["t"],
        }

    got = _read(_book_of(_code("1", [err("First"), err("Second")])))
    assert got.cells[0].error["name"] == "Second"
    assert got.report.errors_replaced == 1


def test_a_title_over_the_limit_is_cut_and_counted() -> None:
    got = _read(_book_of(_code(), metadata={"beanie": {"title": "t" * 200}}))
    assert got.title == "t" * 120
    assert got.report.title_cut == 1


def test_a_cell_or_an_output_that_is_not_an_object_is_skipped_and_counted() -> (
    None
):
    data = _book_of(_code("1", ["not an output"]), "not a cell")
    got = _read(data)
    assert len(got.cells) == 1
    assert got.report.skipped_cells == 1
    assert got.report.skipped_outputs == 1


def test_a_value_of_our_kind_given_as_a_json_string_is_read() -> None:
    table = {
        "columns": ["a"],
        "rows": [[{"kind": "int", "text": "1", "full": "1"}]],
        "total": 1,
    }
    got = _read(
        _book_of(_code("1", [_result({TABLE_MIME: json.dumps(table)})]))
    )
    assert got.cells[0].outputs[0]["type"] == "table"


def test_a_value_of_our_kind_that_cannot_be_read_falls_back_to_the_text() -> (
    None
):
    data = {TABLE_MIME: "{not json", "text/plain": "fallback"}
    got = _read(_book_of(_code("1", [_result(data)])))
    assert got.cells[0].outputs == [{"type": "text", "text": "fallback"}]


def test_a_value_of_our_kind_that_is_not_a_table_falls_back_to_the_text() -> (
    None
):
    data = {TABLE_MIME: {"rows": "wrong"}, "text/plain": "fallback"}
    got = _read(_book_of(_code("1", [_result(data)])))
    assert got.cells[0].outputs == [{"type": "text", "text": "fallback"}]


def test_a_mime_bundle_that_is_not_an_object_gives_the_note() -> None:
    out = {"output_type": "execute_result", "data": "nonsense"}
    got = _read(_book_of(_code("1", [out])))
    assert got.cells[0].outputs == [{"type": "text", "text": DROPPED_NOTE}]


def test_a_generated_id_never_repeats_an_id_of_the_file() -> None:
    nameless = _code("2")
    del nameless["id"]
    got = _read(_book_of(_code("1", id="c1"), nameless))
    assert [c.id for c in got.cells] == ["c1", "c2"]
    other = _code("3")
    del other["id"]
    got = _read(_book_of(_code("1", id="c1"), _code("2", id="c2"), other))
    assert len({c.id for c in got.cells}) == 3


def test_the_status_of_a_cell_is_written_to_the_export() -> None:
    book = _make_book()
    book.cells[0].status = "ok"
    meta = _exported_code_cell(book)["metadata"]
    assert meta["beanie"]["status"] == "ok"


def test_a_text_cell_keeps_its_metadata_in_the_export() -> None:
    notebooks = Notebooks(server_dsn(), None, [])
    data = _book_of(
        {
            "cell_type": "markdown",
            "id": "t",
            "metadata": {"tags": ["intro"]},
            "source": "hello",
        }
    )
    book, _ = notebooks.import_ipynb("me", json.dumps(data))
    cell = [c for c in to_ipynb(book)["cells"] if c["id"] == "t"][0]
    assert cell["metadata"]["tags"] == ["intro"]


def test_a_generated_id_never_takes_an_id_that_a_later_cell_has() -> None:
    nameless = _code("1")
    del nameless["id"]
    got = _read(_book_of(nameless, _code("2", id="c1")))
    assert [c.id for c in got.cells] == ["c2", "c1"]


def test_a_cell_added_after_an_import_never_repeats_an_id() -> None:
    notebooks = Notebooks(server_dsn(), None, [])
    book, _ = notebooks.import_ipynb(
        "me", json.dumps(_book_of(_code("1", id="c1"), _code("2", id="c2")))
    )
    made = book.add_cell()
    assert made.id not in {"c1", "c2"}
    assert len({c.id for c in book.cells}) == 3


# ------------------------------------------------------------ setup cell


def test_the_export_starts_with_a_hidden_cell_that_sets_the_notebook_up() -> (
    None
):
    first = _code_cells(to_ipynb(_make_book()))[0]
    assert first["source"] == SETUP_LINES
    assert first["metadata"]["jupyter"] == {"source_hidden": True}
    assert first["outputs"] == []


def test_the_setup_cell_comes_after_the_note_and_before_the_cells() -> None:
    cells = to_ipynb(_make_book())["cells"]
    assert [c["id"] for c in cells][:2] == ["note", "setup"]


def test_a_notebook_whose_first_cell_is_the_setup_gets_no_second_one() -> None:
    book = _make_book()
    book.cells[0].code = (
        "from beanie.notebook import setup\n"
        "nb = await setup()   # my own words\n"
        "client, db, chart = nb.client, nb.db, nb.chart\n"
    )
    setups = [
        c
        for c in _code_cells(to_ipynb(book))
        if "setup" in "".join(c["source"])
    ]
    assert len(setups) == 1


def test_the_setup_cell_is_taken_away_by_its_structure_not_by_a_label() -> (
    None
):
    data = _book_of(
        _code("".join(SETUP_LINES), id="s"),
        _code("x = 1", id="b"),
    )
    got = _read(data)
    assert [c.id for c in got.cells] == ["b"]
    assert got.report.setup_removed == 1


def test_the_setup_cell_is_taken_away_whatever_its_comments_and_spacing() -> (
    None
):
    source = (
        "from beanie.notebook import setup\n\n\n"
        "nb = await setup()  # here\n"
        "client, db, chart = nb.client, nb.db, nb.chart\n"
    )
    got = _read(_book_of(_code(source, id="s"), _code("1", id="b")))
    assert [c.id for c in got.cells] == ["b"]


def test_a_label_does_not_make_a_cell_the_setup_cell() -> None:
    labelled = _code(
        "print('mine')",
        id="s",
        metadata={"jupyter": {"source_hidden": True}},
    )
    got = _read(_book_of(labelled, _code("1", id="b")))
    assert [c.id for c in got.cells] == ["s", "b"]
    assert got.report.setup_removed == 0


def test_an_edited_setup_cell_is_kept() -> None:
    edited = "".join(SETUP_LINES) + "\nprint(db.name)\n"
    got = _read(_book_of(_code(edited, id="s"), _code("1", id="b")))
    assert [c.id for c in got.cells] == ["s", "b"]


def test_a_setup_cell_that_is_not_the_first_code_cell_is_kept() -> None:
    got = _read(
        _book_of(_code("1", id="a"), _code("".join(SETUP_LINES), id="s"))
    )
    assert [c.id for c in got.cells] == ["a", "s"]


def test_the_export_of_an_import_has_one_setup_cell_only() -> None:
    notebooks = Notebooks(server_dsn(), None, [])
    once = notebooks.import_ipynb("me", json.dumps(to_ipynb(_make_book())))[0]
    again = notebooks.import_ipynb("me", json.dumps(to_ipynb(once)))[0]
    assert len(_code_cells(to_ipynb(again))) == len(
        _code_cells(to_ipynb(once))
    )
    assert [c.id for c in again.cells] == [c.id for c in once.cells]


def test_the_ids_of_the_export_are_unique_even_if_a_cell_is_called_setup_or_note() -> (
    None
):
    data = _book_of(
        _code("1", id="setup"),
        {
            "cell_type": "markdown",
            "id": "note",
            "metadata": {},
            "source": "my own note",
        },
        _code("2", id="c9"),
    )
    notebooks = Notebooks(server_dsn(), None, [])
    book, _ = notebooks.import_ipynb("me", json.dumps(data))
    ids = [c["id"] for c in to_ipynb(book)["cells"]]
    assert len(ids) == len(set(ids))
    assert {"setup", "note", "c9"} <= set(ids)


def test_read_ipynb_enforces_max_upload_before_parsing_and_catches_recursion_and_object_bombs() -> (
    None
):
    small_limits = NotebookLimits(max_upload=512)
    with pytest.raises(NotebookError) as over_upload:
        read_ipynb(b" " * 513, small_limits)
    assert code_of(over_upload.value) == "upload"
    assert "max_upload" in str(over_upload.value)
    assert "max_upload" in over_upload.value.beanie_hint

    deep_json = b"[" * 200_000 + b"]" * 200_000
    with pytest.raises(NotebookError) as deep_err:
        read_ipynb(deep_json, LIMITS)
    assert code_of(deep_err.value) == "format"
    assert "not a notebook" in str(deep_err.value).lower()
    assert "Upload a .ipynb file" in deep_err.value.beanie_hint

    # Object bomb placed inside metadata with 0 cells: passes max_upload,
    # max_file_compressed, and max_cells on unfixed code, so it must be
    # refused by a structural JSON object bound without building 200k dicts.
    metadata_object_bomb = (
        b'{"nbformat":4,"metadata":{"junk":['
        + b",".join([b"{}"] * 200_000)
        + b']},"cells":[]}'
    )
    with pytest.raises(NotebookError) as bomb_err:
        read_ipynb(metadata_object_bomb, LIMITS)
    assert code_of(bomb_err.value) == "format"
    assert "too complex" in str(bomb_err.value).lower()
    assert "Upload a smaller .ipynb file" in bomb_err.value.beanie_hint

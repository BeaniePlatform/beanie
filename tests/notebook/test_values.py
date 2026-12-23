"""Unit tests for notebook kernel value formatting, cell error safety, and message fitting."""

from __future__ import annotations

import time
import uuid
from typing import Any
from urllib.parse import urlunsplit

import pytest
from bson import Binary
from bson.binary import UUID_SUBTYPE

from beanie._cells import describe
from beanie.exceptions import UsageError
from beanie.notebook._kernel import cell, protocol, scrub, values
from beanie.notebook._limits import NotebookLimits

pytestmark = pytest.mark.unit


def test_table_for_stops_at_column_limit_in_linear_time_for_wide_rows() -> (
    None
):
    first_row = {f"col_{i}": i for i in range(10)}
    wide_row = {**first_row, **{f"extra_{i}": i + 100 for i in range(4_990)}}
    rows = [first_row, *[dict(wide_row) for _ in range(199)]]

    start = time.monotonic()
    table = values.table_for(rows)
    elapsed = time.monotonic() - start

    assert table is not None
    assert table["type"] == "table"
    max_cols = NotebookLimits().max_columns
    expected_columns = [f"col_{i}" for i in range(10)] + [
        f"extra_{i}" for i in range(max_cols - 10)
    ]
    assert table["columns"] == expected_columns
    assert len(table["rows"]) == 200
    assert table["rows"][0][0]["text"] == "0"
    assert table["rows"][0][10]["kind"] == "null"
    assert table["rows"][1][10]["text"] == "100"
    assert elapsed < 0.5, f"table_for took {elapsed:.3f}s on 200x5000 rows"


def test_table_for_truncates_and_scrubs_column_names() -> None:
    secret_uri = urlunsplit(
        ("mongodb", "alice:s3cr3tPass@db.example.com", "/app", "", "")
    )
    max_col = NotebookLimits().max_column_name
    huge_key = "k" * 100_000
    secret_key = f"uri_{secret_uri}"
    boundary_key = f"{'p' * (max_col - 15)}{secret_uri}"
    values.use_scrubber(secret_uri)
    try:
        table = values.table_for(
            [{huge_key: 1, secret_key: 2, boundary_key: 3}]
        )
    finally:
        values.use_scrubber(None)

    assert table is not None
    columns = table["columns"]
    assert len(columns) == 3
    assert columns[0] == f"{'k' * max_col} [cut, 100000 characters]"
    assert scrub.MASK in columns[1]
    assert "s3cr3tPass" not in columns[1]
    assert "s3cr3tPass" not in columns[2]
    assert "s3cr" not in columns[2]
    assert table["rows"][0][0]["text"] == "1"
    assert table["rows"][0][1]["text"] == "2"
    assert table["rows"][0][2]["text"] == "3"


@pytest.mark.parametrize("bad_value", [b"abc", b"", 123, None])
def test_stream_write_rejects_non_string_with_usage_error(
    bad_value: Any,
) -> None:
    sink: list[values.Output] = []
    stream = cell.Stream("stderr", sink, limit=1024)

    with pytest.raises(
        UsageError,
        match=f"string argument expected, got '{type(bad_value).__name__}'",
    ) as caught:
        stream.write(bad_value)

    assert isinstance(caught.value, TypeError)
    assert caught.value.beanie_hint == "Pass a str to stdout/stderr.write()."
    assert sink == []


def test_fit_done_trims_oversized_table_rows_instead_of_dropping_whole_table() -> (
    None
):
    rows = [{"text": "я" * 1000} for _ in range(200)]
    table = values.table_for(rows)
    assert table is not None

    done: dict[str, Any] = {
        "id": "c-table",
        "status": protocol.CellStatus.OK,
        "outputs": [table],
        "error": None,
    }
    fitted = protocol.fit_done(done, protocol.MAX_MESSAGE)
    encoded = protocol.encode(
        protocol.notification(protocol.Method.CELL_DONE, fitted),
        protocol.MAX_MESSAGE,
    )
    assert len(encoded) <= protocol.MAX_MESSAGE
    out_table = fitted["outputs"][0]
    assert out_table["type"] == "table"
    assert len(out_table["rows"]) == 200
    assert out_table["total"] == 200
    assert all(
        cell_item["full"] == ""
        for row in out_table["rows"]
        for cell_item in row
    )

    # Under a tighter message limit where even stripped rows do not all fit,
    # trailing rows are trimmed and `truncated` is set to True.
    tight = protocol.fit_done(done, 30_000)
    tight_encoded = protocol.encode(
        protocol.notification(protocol.Method.CELL_DONE, tight),
        30_000,
    )
    assert len(tight_encoded) <= 30_000
    tight_table = tight["outputs"][0]
    assert tight_table["type"] == "table"
    assert 0 < len(tight_table["rows"]) < 200
    assert tight_table["total"] == 200
    assert tight_table["truncated"] is True


def test_fit_done_trims_wide_table_of_long_cells_and_keeps_leading_rows() -> (
    None
):
    rows = [{col: "a" * 1000 for col in "abcdef"} for _ in range(200)]
    table = values.table_for(rows)
    assert table is not None

    done: dict[str, Any] = {
        "id": "c-wide",
        "status": protocol.CellStatus.OK,
        "outputs": [table],
        "error": None,
    }
    fitted = protocol.fit_done(done, protocol.MAX_MESSAGE)
    encoded = protocol.encode(
        protocol.notification(protocol.Method.CELL_DONE, fitted),
        protocol.MAX_MESSAGE,
    )
    assert len(encoded) <= protocol.MAX_MESSAGE
    out_table = fitted["outputs"][0]
    assert out_table["type"] == "table"
    assert len(out_table["rows"]) == 200
    assert out_table["total"] == 200
    assert all(
        cell_item["full"] == ""
        for row in out_table["rows"]
        for cell_item in row
    )


def test_fit_done_trims_200_by_40_table_preserving_columns_and_leading_rows() -> (
    None
):
    rows = [{f"c{j}": "v" * 200 for j in range(40)} for _ in range(200)]
    table = values.table_for(rows)
    assert table is not None

    done: dict[str, Any] = {
        "id": "c-200x40",
        "status": protocol.CellStatus.OK,
        "outputs": [table],
        "error": None,
    }
    fitted = protocol.fit_done(done, protocol.MAX_MESSAGE)
    encoded = protocol.encode(
        protocol.notification(protocol.Method.CELL_DONE, fitted),
        protocol.MAX_MESSAGE,
    )
    assert len(encoded) <= protocol.MAX_MESSAGE
    out_table = fitted["outputs"][0]
    assert out_table["type"] == "table"
    assert len(out_table["columns"]) == 40
    assert 0 < len(out_table["rows"]) < 200
    assert out_table["total"] == 200
    assert out_table["truncated"] is True


def test_fit_done_strips_table_full_field_before_dropping_rows() -> None:
    rows = [{"body": "m" * 400} for _ in range(10)]
    table = values.table_for(rows)
    assert table is not None
    # Pick a limit where the table with `full` (400 chars * 10 rows > 4000 bytes)
    # does NOT fit, but with `full=""` (~150 bytes * 10 rows < 2500 bytes) ALL 10 rows fit.
    limit = 3_000
    done: dict[str, Any] = {
        "id": "c-strip-full",
        "status": protocol.CellStatus.OK,
        "outputs": [table],
        "error": None,
    }
    fitted = protocol.fit_done(done, limit)
    encoded = protocol.encode(
        protocol.notification(protocol.Method.CELL_DONE, fitted),
        limit,
    )
    assert len(encoded) <= limit
    out_table = fitted["outputs"][0]
    assert out_table["type"] == "table"
    assert len(out_table["rows"]) == 10
    assert all(
        cell_item["full"] == ""
        for row in out_table["rows"]
        for cell_item in row
    )


def test_fit_done_reports_encoding_error_instead_of_too_big() -> None:
    done: dict[str, Any] = {
        "id": "c-enc",
        "status": protocol.CellStatus.OK,
        "outputs": [
            {
                "type": "stream",
                "name": "stdout",
                "text": "a line that matters\n",
            },
            {"type": "chart", "spec": {"bad": float("nan")}},
            {"type": "text", "text": "42"},
        ],
        "error": None,
    }
    fitted = protocol.fit_done(done, protocol.MAX_MESSAGE)
    encoded = protocol.encode(
        protocol.notification(protocol.Method.CELL_DONE, fitted),
        protocol.MAX_MESSAGE,
    )
    assert len(encoded) <= protocol.MAX_MESSAGE
    all_text = " ".join(
        str(item.get("text", ""))
        for item in fitted["outputs"]
        if isinstance(item, dict)
    )
    assert protocol.TOO_BIG not in all_text
    assert "a line that matters" in all_text
    assert "42" in all_text
    assert "encod" in all_text.lower()
    assert "chart" in all_text.lower()


async def test_run_cell_catches_system_exit_broken_str_and_null_byte_compile() -> (
    None
):
    namespace: dict[str, Any] = {"kept": 123}

    sink_exit: list[values.Output] = []
    err_exit = await cell.run_cell("raise SystemExit(1)", namespace, sink_exit)
    assert err_exit is not None
    assert err_exit["name"] == "SystemExit"
    assert err_exit["message"]
    assert "SystemExit" in err_exit["trace"]
    assert namespace["kept"] == 123

    sink_broken: list[values.Output] = []
    err_broken = await cell.run_cell(
        "class Broken(Exception):\n"
        "    def __str__(self):\n"
        "        raise RuntimeError('str failed')\n"
        "raise Broken()\n",
        namespace,
        sink_broken,
    )
    assert err_broken is not None
    assert err_broken["name"] == "Broken"
    assert err_broken["message"]
    assert (
        "str failed" in err_broken["message"]
        or "Broken" in err_broken["message"]
    )
    assert "Broken" in err_broken["trace"]
    assert namespace["kept"] == 123

    sink_null: list[values.Output] = []
    err_null = await cell.run_cell("x = '\x00'", namespace, sink_null)
    assert err_null is not None
    assert err_null["name"] in {"ValueError", "SyntaxError"}
    assert "null" in err_null["message"].lower()
    assert err_null["name"] in err_null["trace"]
    assert namespace["kept"] == 123


def test_table_for_handles_mixed_string_and_non_string_keys() -> None:
    assert values.table_for([]) is None
    assert values.table_for([123]) is None
    table = values.table_for([{1: "from-int"}, {"1": "from-str"}])
    assert table is not None
    assert table["columns"] == ["1"]
    assert table["rows"][0][0]["text"] == "from-int"
    assert table["rows"][1][0]["text"] == "from-str"


def test_fit_done_falls_back_to_note_when_single_table_row_cannot_fit() -> (
    None
):
    table = values.table_for([{"col": "x" * 100}])
    assert table is not None
    done: dict[str, Any] = {
        "id": "c-tiny",
        "status": protocol.CellStatus.OK,
        "outputs": [table],
        "error": None,
    }
    fitted = protocol.fit_done(done, limit=180)
    assert fitted["outputs"] == [{"type": "text", "text": protocol.TOO_BIG}]


def test_split_text_for_message_handles_empty_and_multi_chunk_text() -> None:
    def build(chunk: str) -> dict[str, Any]:
        return protocol.notification(
            protocol.Method.CELL_OUTPUT,
            {
                "id": "c1",
                "item": {"type": "stream", "name": "stdout", "text": chunk},
            },
        )

    assert protocol.split_text_for_message(build, "", 200) == []
    assert protocol.split_text_for_message(build, "hi", 200) == ["hi"]
    pieces = protocol.split_text_for_message(build, "я" * 40, 180)
    assert len(pieces) > 1
    assert "".join(pieces) == "я" * 40
    assert all(len(protocol.encode(build(p), 180)) <= 180 for p in pieces)


def test_stream_live_emitter_scrubs_split_secrets_truncates_and_drains_held() -> (
    None
):
    secret_uri = urlunsplit(
        ("mongodb", "alice:s3cr3tLive@db.example.com", "/app", "", "")
    )
    half = len(secret_uri) // 2
    emitted: list[tuple[str, str]] = []
    sink: list[values.Output] = []

    values.use_scrubber(secret_uri)
    try:
        stream = cell.Stream(
            "stdout",
            sink,
            limit=80,
            on_write=lambda n, t: emitted.append((n, t)),
        )
        assert stream.write("") == 0
        # Split secret across two writes: nothing leaks before completion.
        stream.write(secret_uri[:half])
        assert not any("s3cr3t" in chunk for _, chunk in emitted)
        stream.write(secret_uri[half:] + " ")
        assert any(scrub.MASK in chunk for _, chunk in emitted)

        # Partial non-secret prefix held until drain_held().
        stream.write("mongodb:")
        before_drain = "".join(chunk for _, chunk in emitted)
        stream.drain_held()
        after_drain = "".join(chunk for _, chunk in emitted)
        assert "mongodb:" in after_drain
        assert len(after_drain) > len(before_drain)

        # Overflowing the limit drops any trailing secret prefix and appends cut_note.
        stream.write("z" * 100 + secret_uri[:half])
        stream.write("ignored-after-done")
        combined = "".join(chunk for _, chunk in emitted)
        assert "more output was cut" in combined
        assert "s3cr3t" not in combined
    finally:
        values.use_scrubber(None)


async def test_run_cell_propagates_cancelled_error() -> None:
    import asyncio

    namespace: dict[str, Any] = {}
    sink: list[values.Output] = []
    task = asyncio.create_task(
        cell.run_cell(
            "import asyncio\nawait asyncio.sleep(10)", namespace, sink
        )
    )
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_stream_without_scrubber_without_callback_and_secret_tail_overflow() -> (
    None
):
    # on_write=None path
    sink_plain: list[values.Output] = []
    plain_stream = cell.Stream("stdout", sink_plain, limit=100)
    plain_stream.write("hello")
    assert sink_plain == [
        {"type": "stream", "name": "stdout", "text": "hello"}
    ]

    # on_write present with scrubber=None (normal write + overflow)
    emitted_plain: list[tuple[str, str]] = []
    values.use_scrubber(None)
    stream_no_scrub = cell.Stream(
        "stdout",
        [],
        limit=10,
        on_write=lambda n, t: emitted_plain.append((n, t)),
    )
    stream_no_scrub.write("12345")
    stream_no_scrub.write("6789012345")
    assert emitted_plain[0] == ("stdout", "12345")
    assert "more output was cut" in emitted_plain[1][1]

    # Overflow whose cut boundary lands inside a partial secret prefix (drop > 0)
    secret_uri = urlunsplit(
        ("mongodb", "alice:s3cr3t@db.example.com", "/app", "", "")
    )
    emitted_tail: list[tuple[str, str]] = []
    values.use_scrubber(secret_uri)
    try:
        stream_tail = cell.Stream(
            "stdout",
            [],
            limit=10,
            on_write=lambda n, t: emitted_tail.append((n, t)),
        )
        stream_tail.write("abcde" + secret_uri[:10])
        assert len(emitted_tail) == 1
        assert emitted_tail[0][1].startswith("abcde\n[more output was cut")
        assert "mongo" not in emitted_tail[0][1]
    finally:
        values.use_scrubber(None)


def test_failure_falls_back_when_traceback_formatting_raises() -> None:
    class ExplodingCause(Exception):
        def __getattribute__(self, name: str) -> Any:
            if name == "__cause__":
                raise RuntimeError("cause boom")
            return super().__getattribute__(name)

    err = cell.failure(ExplodingCause("broken cause"))
    assert err["name"] == "ExplodingCause"
    assert err["message"] == "broken cause"
    assert err["trace"] == "ExplodingCause: broken cause\n"


def test_describe_renders_bson_uuid_binary_as_canonical_uuid_and_keeps_other_binary() -> (
    None
):
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    bson_uid = Binary.from_uuid(uid)
    assert bson_uid.subtype == UUID_SUBTYPE

    plain = describe(bson_uid)
    assert plain.type == "uuid"
    assert plain.kind == "id"
    assert plain.text == str(uid)
    assert plain.full == str(uid)

    in_table = describe(bson_uid, table=True)
    assert in_table.type == "uuid"
    assert in_table.kind == "id"
    assert in_table.text == str(uid)
    assert in_table.full == str(uid)

    short_table = describe(bson_uid, table=True, short=10)
    assert short_table.type == "uuid"
    assert short_table.kind == "id"
    assert short_table.text.endswith("…")
    assert short_table.full == str(uid)

    generic_16 = describe(Binary(b"\x00" * 16, subtype=0))
    assert generic_16.type == "binary"
    assert generic_16.kind == "neutral"
    assert generic_16.text == "16 bytes"

    malformed_uuid = describe(Binary(b"short", subtype=UUID_SUBTYPE))
    assert malformed_uuid.type == "binary"
    assert malformed_uuid.kind == "neutral"
    assert malformed_uuid.text == "5 bytes"

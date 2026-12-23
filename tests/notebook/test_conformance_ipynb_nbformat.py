"""Differential conformance of Beanie notebook export/import against nbformat v4.5 JSON Schema."""

from __future__ import annotations

import base64
import json
from typing import Any

import jsonschema
import pytest

from beanie.notebook._limits import LIMITS
from beanie.platform.admin._notebook_ipynb import (
    CHART_MIME,
    TABLE_MIME,
    read_ipynb,
)
from beanie.platform.admin._notebooks import (
    Notebook,
    NotebookCell,
    Notebooks,
    to_ipynb,
)
from tests.support.database import server_dsn

pytestmark = pytest.mark.unit

# Official Jupyter nbformat v4.5 JSON Schema (Draft-07 compatible).
# Source specification: https://github.com/jupyter/nbformat/blob/main/nbformat/v4/nbformat.v4.5.schema.json
NBFORMAT_V45_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "description": "Jupyter Notebook v4.5 JSON schema.",
    "type": "object",
    "additionalProperties": False,
    "required": ["metadata", "nbformat_minor", "nbformat", "cells"],
    "properties": {
        "metadata": {
            "type": "object",
            "additionalProperties": True,
            "properties": {
                "kernelspec": {
                    "type": "object",
                    "required": ["name", "display_name"],
                    "properties": {
                        "name": {"type": "string"},
                        "display_name": {"type": "string"},
                        "language": {"type": "string"},
                    },
                    "additionalProperties": True,
                },
                "language_info": {
                    "type": "object",
                    "required": ["name"],
                    "properties": {
                        "name": {"type": "string"},
                        "codemirror_mode": {
                            "oneOf": [{"type": "string"}, {"type": "object"}]
                        },
                        "file_extension": {"type": "string"},
                        "mimetype": {"type": "string"},
                        "pygments_lexer": {"type": "string"},
                    },
                    "additionalProperties": True,
                },
                "orig_nbformat": {"type": "integer", "minimum": 1},
                "title": {"type": "string"},
                "authors": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": True,
                    },
                },
            },
        },
        "nbformat_minor": {"type": "integer", "minimum": 5, "maximum": 5},
        "nbformat": {"type": "integer", "minimum": 4, "maximum": 4},
        "cells": {
            "type": "array",
            "items": {"$ref": "#/definitions/cell"},
        },
    },
    "definitions": {
        "cell": {
            "oneOf": [
                {"$ref": "#/definitions/raw_cell"},
                {"$ref": "#/definitions/markdown_cell"},
                {"$ref": "#/definitions/code_cell"},
            ]
        },
        "raw_cell": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "cell_type", "metadata", "source"],
            "properties": {
                "id": {"$ref": "#/definitions/misc/cell_id"},
                "cell_type": {"enum": ["raw"]},
                "metadata": {
                    "type": "object",
                    "additionalProperties": True,
                    "properties": {
                        "format": {"type": "string"},
                        "jupyter": {"type": "object"},
                        "name": {"$ref": "#/definitions/misc/metadata_name"},
                        "tags": {"$ref": "#/definitions/misc/metadata_tags"},
                    },
                },
                "attachments": {"$ref": "#/definitions/misc/media"},
                "source": {"$ref": "#/definitions/misc/source"},
            },
        },
        "markdown_cell": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "cell_type", "metadata", "source"],
            "properties": {
                "id": {"$ref": "#/definitions/misc/cell_id"},
                "cell_type": {"enum": ["markdown"]},
                "metadata": {
                    "type": "object",
                    "additionalProperties": True,
                    "properties": {
                        "name": {"$ref": "#/definitions/misc/metadata_name"},
                        "tags": {"$ref": "#/definitions/misc/metadata_tags"},
                        "jupyter": {"type": "object"},
                    },
                },
                "attachments": {"$ref": "#/definitions/misc/media"},
                "source": {"$ref": "#/definitions/misc/source"},
            },
        },
        "code_cell": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "id",
                "cell_type",
                "metadata",
                "source",
                "outputs",
                "execution_count",
            ],
            "properties": {
                "id": {"$ref": "#/definitions/misc/cell_id"},
                "cell_type": {"enum": ["code"]},
                "metadata": {
                    "type": "object",
                    "additionalProperties": True,
                    "properties": {
                        "jupyter": {"type": "object"},
                        "execution": {"type": "object"},
                        "collapsed": {"type": "boolean"},
                        "scrolled": {
                            "oneOf": [
                                {"type": "boolean"},
                                {"enum": ["auto"]},
                            ]
                        },
                        "name": {"$ref": "#/definitions/misc/metadata_name"},
                        "tags": {"$ref": "#/definitions/misc/metadata_tags"},
                    },
                },
                "source": {"$ref": "#/definitions/misc/source"},
                "outputs": {
                    "type": "array",
                    "items": {"$ref": "#/definitions/output"},
                },
                "execution_count": {
                    "$ref": "#/definitions/misc/execution_count"
                },
            },
        },
        "output": {
            "oneOf": [
                {"$ref": "#/definitions/execute_result"},
                {"$ref": "#/definitions/display_data"},
                {"$ref": "#/definitions/stream"},
                {"$ref": "#/definitions/error"},
            ]
        },
        "execute_result": {
            "type": "object",
            "additionalProperties": False,
            "required": ["output_type", "data", "metadata", "execution_count"],
            "properties": {
                "output_type": {"enum": ["execute_result"]},
                "execution_count": {
                    "$ref": "#/definitions/misc/execution_count"
                },
                "data": {"$ref": "#/definitions/misc/mimebundle"},
                "metadata": {"$ref": "#/definitions/misc/output_metadata"},
            },
        },
        "display_data": {
            "type": "object",
            "additionalProperties": False,
            "required": ["output_type", "data", "metadata"],
            "properties": {
                "output_type": {"enum": ["display_data"]},
                "data": {"$ref": "#/definitions/misc/mimebundle"},
                "metadata": {"$ref": "#/definitions/misc/output_metadata"},
            },
        },
        "stream": {
            "type": "object",
            "additionalProperties": False,
            "required": ["output_type", "name", "text"],
            "properties": {
                "output_type": {"enum": ["stream"]},
                "name": {"type": "string"},
                "text": {"$ref": "#/definitions/misc/multiline_string"},
            },
        },
        "error": {
            "type": "object",
            "additionalProperties": False,
            "required": ["output_type", "ename", "evalue", "traceback"],
            "properties": {
                "output_type": {"enum": ["error"]},
                "ename": {"type": "string"},
                "evalue": {"type": "string"},
                "traceback": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
        },
        "misc": {
            "cell_id": {
                "type": "string",
                "pattern": "^[a-zA-Z0-9-_]+$",
                "minLength": 1,
                "maxLength": 64,
            },
            "execution_count": {
                "type": ["integer", "null"],
                "minimum": 0,
            },
            "metadata_name": {"type": "string"},
            "metadata_tags": {
                "type": "array",
                "uniqueItems": True,
                "items": {"type": "string", "pattern": "^[^,]+$"},
            },
            "multiline_string": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                ]
            },
            "source": {"$ref": "#/definitions/misc/multiline_string"},
            "mimebundle": {
                "type": "object",
                "properties": {
                    "application/json": {},
                },
                "patternProperties": {
                    r"^application/.*\+json$": {},
                    r"^text/.*$": {
                        "$ref": "#/definitions/misc/multiline_string"
                    },
                },
                "additionalProperties": {
                    "anyOf": [
                        {"$ref": "#/definitions/misc/multiline_string"},
                        {"type": "object"},
                    ]
                },
            },
            "media": {
                "type": "object",
                "additionalProperties": {
                    "$ref": "#/definitions/misc/mimebundle"
                },
            },
            "output_metadata": {
                "type": "object",
                "additionalProperties": True,
            },
        },
    },
}

VALIDATOR = jsonschema.Draft7Validator(NBFORMAT_V45_SCHEMA)
MINIMAL_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
).decode("ascii")


def _new_notebook(title: str) -> Notebook:
    return Notebooks(server_dsn(), None, []).create("analyst", title)


def _assert_valid_nbformat_v45(document: dict[str, Any]) -> None:
    errors = sorted(
        VALIDATOR.iter_errors(document), key=lambda e: list(e.path)
    )
    assert not errors, "\n".join(
        f"{list(err.path)}: {err.message}" for err in errors
    )
    cell_ids = [cell["id"] for cell in document["cells"]]
    assert len(cell_ids) == len(set(cell_ids)), (
        f"duplicate cell IDs: {cell_ids}"
    )


def _build_rich_notebook() -> Notebook:
    notebook = _new_notebook("Conformance Notebook")
    notebook.cells = [
        NotebookCell(
            "intro",
            code="# Analysis\n\nSummary of **monthly** totals.",
            kind="text",
        ),
        NotebookCell("empty-code", code="", kind="code"),
        NotebookCell("empty-md", code="", kind="text"),
        NotebookCell(
            "streams-and-text",
            code='print("hello")\n42',
            kind="code",
            count=1,
            status="ok",
            outputs=[
                {"type": "stream", "name": "stdout", "text": "hello\n"},
                {"type": "stream", "name": "stderr", "text": "notice\n"},
                {"type": "text", "text": "42"},
            ],
        ),
        NotebookCell(
            "table-and-chart",
            code="await show_report()",
            kind="code",
            count=2,
            status="ok",
            outputs=[
                {
                    "type": "table",
                    "columns": ["region", "revenue"],
                    "rows": [
                        [
                            {
                                "kind": "string",
                                "text": "EMEA",
                                "full": "EMEA",
                            },
                            {"kind": "int", "text": "1200", "full": "1200"},
                        ],
                        [
                            {
                                "kind": "string",
                                "text": "APAC",
                                "full": "APAC",
                            },
                            {"kind": "int", "text": "950", "full": "950"},
                        ],
                    ],
                    "total": 2,
                    "truncated": False,
                    "source": "orders",
                },
                {
                    "type": "chart",
                    "kind": "bar",
                    "x": "region",
                    "y": "revenue",
                    "columns": {
                        "region": ["EMEA", "APAC"],
                        "revenue": [1200, 950],
                    },
                    "options": {"title": "Revenue by region"},
                },
                {
                    "type": "chart",
                    "kind": "hist",
                    "x": "latency",
                    "columns": {"latency": [10, 12, 15, 22, 30]},
                    "options": {"title": "Latency distribution"},
                },
                {
                    "type": "image",
                    "mime": "image/png",
                    "data": MINIMAL_PNG_B64,
                },
            ],
        ),
        NotebookCell(
            "failing-cell",
            code="1 / 0",
            kind="code",
            count=3,
            status="error",
            error={
                "name": "ZeroDivisionError",
                "message": "division by zero",
                "trace": "Traceback (most recent call last):\nZeroDivisionError: division by zero",
            },
        ),
    ]
    return notebook


def test_nbformat_v45_schema_rejects_malformed_documents() -> None:
    """Prove the JSON Schema validator itself rejects real nbformat v4.5 violations."""
    valid = to_ipynb(_build_rich_notebook())
    _assert_valid_nbformat_v45(valid)

    bad_minor = {**valid, "nbformat_minor": 4}
    assert not VALIDATOR.is_valid(bad_minor)

    extra_root = {**valid, "unexpected_key": True}
    assert not VALIDATOR.is_valid(extra_root)

    bad_cell_id = json.loads(json.dumps(valid))
    bad_cell_id["cells"][0]["id"] = "bad id with spaces!"
    assert not VALIDATOR.is_valid(bad_cell_id)

    missing_exec_count = json.loads(json.dumps(valid))
    code_cell = next(
        c for c in missing_exec_count["cells"] if c["cell_type"] == "code"
    )
    del code_cell["execution_count"]
    assert not VALIDATOR.is_valid(missing_exec_count)


@pytest.mark.parametrize("stored", [False, True])
def test_to_ipynb_conforms_to_official_nbformat_v45_schema(
    stored: bool,
) -> None:
    notebook = _build_rich_notebook()
    keep = (lambda c: True) if stored else None
    exported = to_ipynb(notebook, stored=stored, keep=keep)

    _assert_valid_nbformat_v45(exported)
    assert exported["nbformat"] == 4
    assert exported["nbformat_minor"] == 5

    # Ensure JSON serialization round-trip preserves schema conformance.
    reparsed = json.loads(json.dumps(exported))
    _assert_valid_nbformat_v45(reparsed)


def test_to_ipynb_avoids_cell_id_collisions_with_note_and_setup() -> None:
    notebook = _new_notebook("Collision Check")
    notebook.cells = [
        NotebookCell("note", code="user markdown", kind="text"),
        NotebookCell("setup", code="x = 1", kind="code", count=1, status="ok"),
    ]
    exported = to_ipynb(notebook)
    _assert_valid_nbformat_v45(exported)
    ids = [cell["id"] for cell in exported["cells"]]
    assert ids == ["note-2", "setup-2", "note", "setup"]


def test_to_ipynb_and_read_ipynb_round_trip_preserves_cells_and_outputs() -> (
    None
):
    notebook = _build_rich_notebook()
    exported = to_ipynb(notebook)
    _assert_valid_nbformat_v45(exported)

    imported = read_ipynb(json.dumps(exported), LIMITS)
    assert imported.title == "Conformance Notebook"
    assert imported.report.notes_removed == 1
    assert imported.report.setup_removed == 1
    assert imported.report.skipped_cells == 0
    assert imported.report.skipped_outputs == 0
    assert imported.report.dropped == {}
    assert [c.id for c in imported.cells] == [c.id for c in notebook.cells]
    assert [c.kind for c in imported.cells] == [c.kind for c in notebook.cells]
    assert [c.code for c in imported.cells] == [c.code for c in notebook.cells]

    stream_cell = imported.cells[3]
    assert stream_cell.count == 1
    assert [o["type"] for o in stream_cell.outputs] == [
        "stream",
        "stream",
        "text",
    ]
    assert stream_cell.outputs[0] == {
        "type": "stream",
        "name": "stdout",
        "text": "hello\n",
    }
    assert stream_cell.outputs[1] == {
        "type": "stream",
        "name": "stderr",
        "text": "notice\n",
    }
    assert stream_cell.outputs[2] == {"type": "text", "text": "42"}

    rich_cell = imported.cells[4]
    assert rich_cell.count == 2
    assert [o["type"] for o in rich_cell.outputs] == [
        "table",
        "chart",
        "chart",
        "image",
    ]
    assert rich_cell.outputs[0]["columns"] == ["region", "revenue"]
    assert rich_cell.outputs[1]["kind"] == "bar"
    assert rich_cell.outputs[2]["kind"] == "hist"
    assert rich_cell.outputs[3] == {
        "type": "image",
        "mime": "image/png",
        "data": MINIMAL_PNG_B64,
    }

    err_cell = imported.cells[5]
    assert err_cell.error is not None
    assert err_cell.error["name"] == "ZeroDivisionError"
    assert err_cell.error["message"] == "division by zero"

    # Re-exporting the imported notebook must also validate against nbformat v4.5.
    rebuilt = _new_notebook(imported.title)
    rebuilt.cells = imported.cells
    rebuilt.metadata = imported.metadata
    _assert_valid_nbformat_v45(to_ipynb(rebuilt))


def test_read_ipynb_imports_valid_external_nbformat_v45_display_data_and_raw() -> (
    None
):
    """External nbformat v4.5 notebook (with display_data, raw cell, and string source)."""
    external_nb: dict[str, Any] = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {
                "name": "python3",
                "display_name": "Python 3",
                "language": "python",
            },
            "language_info": {"name": "python"},
        },
        "cells": [
            {
                "id": "md-1",
                "cell_type": "markdown",
                "metadata": {},
                "source": "# External Notebook",
            },
            {
                "id": "raw-1",
                "cell_type": "raw",
                "metadata": {"format": "text/plain"},
                "source": ["raw block\n", "second line"],
            },
            {
                "id": "code-display",
                "cell_type": "code",
                "metadata": {},
                "execution_count": 7,
                "source": "display(summary)",
                "outputs": [
                    {
                        "output_type": "display_data",
                        "metadata": {},
                        "data": {
                            "text/plain": ["summary text\n"],
                            "text/html": ["<b>dropped</b>"],
                        },
                    },
                    {
                        "output_type": "display_data",
                        "metadata": {},
                        "data": {
                            "image/png": MINIMAL_PNG_B64,
                        },
                    },
                    {
                        "output_type": "execute_result",
                        "execution_count": 7,
                        "metadata": {},
                        "data": {
                            TABLE_MIME: {
                                "columns": ["k"],
                                "rows": [
                                    [
                                        {
                                            "kind": "string",
                                            "text": "v",
                                            "full": "v",
                                        }
                                    ]
                                ],
                                "total": 1,
                                "truncated": False,
                                "source": "items",
                            },
                            "text/plain": ["k\nv"],
                        },
                    },
                    {
                        "output_type": "execute_result",
                        "execution_count": 7,
                        "metadata": {},
                        "data": {
                            CHART_MIME: {
                                "kind": "line",
                                "x": "day",
                                "y": "count",
                                "columns": {
                                    "day": ["Mon", "Tue"],
                                    "count": [3, 5],
                                },
                                "options": {"title": "Daily"},
                            },
                            "text/plain": [
                                "[line chart] Daily\nMon: 3\nTue: 5"
                            ],
                        },
                    },
                ],
            },
        ],
    }
    _assert_valid_nbformat_v45(external_nb)

    imported = read_ipynb(json.dumps(external_nb), LIMITS)
    assert imported.report.raw_cells == 1
    assert imported.report.dropped == {"text/html": 1}
    assert len(imported.cells) == 3
    assert imported.cells[0].kind == "text"
    assert imported.cells[0].code == "# External Notebook"
    assert imported.cells[1].kind == "text"
    assert imported.cells[1].code == "raw block\nsecond line"
    code_cell = imported.cells[2]
    assert code_cell.count == 7
    assert [o["type"] for o in code_cell.outputs] == [
        "text",
        "image",
        "table",
        "chart",
    ]
    assert code_cell.outputs[0]["text"] == "summary text\n"
    assert code_cell.outputs[1]["data"] == MINIMAL_PNG_B64
    assert code_cell.outputs[2]["columns"] == ["k"]
    assert code_cell.outputs[3]["kind"] == "line"

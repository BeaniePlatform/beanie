"""
Import of an .ipynb file into a notebook of the panel.

The file is a valid nbformat 4 notebook. What is ours lives in
`metadata.beanie` and in our own mime types. The list of output kinds is
closed: text, our table, our chart, errors and streams. Any other kind
(`text/html`, JavaScript and the rest) is dropped here with a note and never
reaches the page. Code is never cut: a file with too many cells or too long a
cell is refused with the number and the limit. What is cut (the output of a
cell over its limit) says so, and the report says how much.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import zlib
from dataclasses import dataclass, field
from typing import Any

from beanie.exceptions import NotebookError
from beanie.notebook._limits import NotebookLimits
from beanie.platform.admin._notebooks import (
    CHART_MIME,
    EXPORT_NOTE,
    TABLE_MIME,
    NotebookCell,
    clean_chart,
    clean_error,
    clean_table,
    is_setup_source,
)

__all__ = [
    "CHART_MIME",
    "TABLE_MIME",
    "Imported",
    "Report",
    "read_ipynb",
]

DEFAULT_TITLE = "Imported notebook"
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DROPPED = "output removed: the type is not supported"
IMAGE_MIME = "image/png"
PNG_SIGNATURE = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])
NOT_A_PICTURE = "output removed: the picture is not valid"
MAX_JSON_OBJECTS = 50_000


@dataclass
class Report:
    """What an import did: nothing is changed without being counted here."""

    cells: int = 0
    raw_cells: int = 0
    ids_made: int = 0
    truncated: int = 0
    notes_removed: int = 0
    setup_removed: int = 0
    errors_replaced: int = 0
    title_cut: int = 0
    skipped_cells: int = 0
    skipped_outputs: int = 0
    dropped: dict[str, int] = field(default_factory=dict)

    def drop(self, name: str) -> None:
        self.dropped[name] = self.dropped.get(name, 0) + 1


@dataclass
class Imported:
    title: str
    cells: list[NotebookCell]
    metadata: dict[str, Any]
    report: Report


def read_ipynb(
    raw: str | bytes,
    limits: NotebookLimits,
) -> Imported:
    data = raw.encode() if isinstance(raw, str) else raw
    if len(data) > limits.max_upload:
        raise NotebookError(
            f"the file is over {limits.max_upload} bytes (max_upload)",
            "upload",
            hint="Cut the file down, or raise max_upload in the panel settings.",
        )
    if len(zlib.compress(data)) > limits.max_file_compressed:
        raise NotebookError(
            f"the file is over {limits.max_file_compressed} bytes compressed "
            "(max_file_compressed)",
            "file",
            hint="Cut the file down, or raise max_file_compressed in the panel settings.",
        )
    seen_objects = 0

    def _bound_objects(obj: dict[str, Any]) -> dict[str, Any]:
        nonlocal seen_objects
        seen_objects += 1
        if seen_objects > MAX_JSON_OBJECTS:
            raise NotebookError(
                "this file is too complex to import as a notebook",
                "format",
                hint="Upload a smaller .ipynb file.",
            )
        return obj

    try:
        book = json.loads(data, object_hook=_bound_objects)
    except (ValueError, RecursionError):
        raise NotebookError(
            "this file is not a notebook: it is not JSON",
            "format",
            hint="Upload a .ipynb file (a JSON file).",
        ) from None
    if (
        not isinstance(book, dict)
        or book.get("nbformat") != 4
        or not isinstance(book.get("cells"), list)
    ):
        raise NotebookError(
            "this file is not a notebook of format 4 (nbformat 4)",
            "format",
            hint="Save the notebook as nbformat 4.",
        )
    report = Report()
    raw_cells = [c for c in book["cells"] if isinstance(c, dict)]
    report.skipped_cells = len(book["cells"]) - len(raw_cells)
    if raw_cells and _is_export_note(raw_cells[0]):
        raw_cells = raw_cells[1:]
        report.notes_removed = 1
    first_code = next(
        (c for c in raw_cells if c.get("cell_type") == "code"), None
    )
    if first_code is not None and is_setup_source(_source(first_code)):
        raw_cells.remove(first_code)
        report.setup_removed = 1
    if len(raw_cells) > limits.max_cells:
        raise NotebookError(
            f"a notebook has at most {limits.max_cells} cells, this file has "
            f"{len(raw_cells)}",
            "cells",
            hint="Split the notebook into two files.",
        )
    meta = book.get("metadata")
    meta = dict(meta) if isinstance(meta, dict) else {}
    ours = meta.get("beanie")
    title = ours.get("title") if isinstance(ours, dict) else None
    cells = _cells(raw_cells, report, limits)
    report.cells = len(cells)
    if isinstance(title, str) and len(title) > limits.max_import_title:
        report.title_cut = 1
    return Imported(
        title=title[: limits.max_import_title]
        if isinstance(title, str) and title.strip()
        else DEFAULT_TITLE,
        cells=cells,
        metadata=meta,
        report=report,
    )


def _source(cell: dict[str, Any]) -> str:
    source = cell.get("source", "")
    if isinstance(source, list):
        return "".join(str(line) for line in source)
    return source if isinstance(source, str) else ""


def _is_export_note(cell: dict[str, Any]) -> bool:
    return (
        cell.get("cell_type") == "markdown"
        and _source(cell).strip() == EXPORT_NOTE
    )


def _cells(
    raw_cells: list[dict[str, Any]], report: Report, limits: NotebookLimits
) -> list[NotebookCell]:
    used = {
        c["id"]
        for c in raw_cells
        if isinstance(c.get("id"), str) and ID.match(c["id"])
    }
    seen: set[str] = set()
    serial = 0
    made: list[NotebookCell] = []
    for item in raw_cells:
        cell_id = item.get("id")
        if not (
            isinstance(cell_id, str)
            and ID.match(cell_id)
            and cell_id not in seen
        ):
            while True:
                serial += 1
                cell_id = f"c{serial}"
                if cell_id not in used and cell_id not in seen:
                    break
            report.ids_made += 1
        seen.add(cell_id)
        code = _source(item)
        if len(code) > limits.max_code:
            raise NotebookError(
                f"a cell has at most {limits.max_code} characters, a cell of this "
                f"file has {len(code)}",
                "code",
                hint="Split the long cell into two.",
            )
        kind = item.get("cell_type")
        meta = item.get("metadata")
        cell = NotebookCell(
            cell_id,
            code=code,
            kind="code" if kind == "code" else "text",
            metadata=dict(meta) if isinstance(meta, dict) else {},
        )
        if kind == "raw":
            report.raw_cells += 1
        if kind == "code":
            count = item.get("execution_count")
            cell.count = count if isinstance(count, int) else None
            _outputs(cell, item.get("outputs"), report, limits)
        made.append(cell)
    return made


_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _outputs(
    cell: NotebookCell, raw: Any, report: Report, limits: NotebookLimits
) -> None:
    left = limits.max_cell_output
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            report.skipped_outputs += 1
            continue
        kind = item.get("output_type")
        if kind == "error":
            if cell.error is not None:
                report.errors_replaced += 1
            trace = _ANSI_ESCAPE.sub(
                "", "\n".join(str(t) for t in item.get("traceback") or [])
            )
            cell.error = clean_error(
                {
                    "name": item.get("ename"),
                    "message": item.get("evalue"),
                    "trace": trace,
                },
                limits,
            )
            continue
        if kind == "stream":
            text = _text(item.get("text"))
            shown = {
                "type": "stream",
                "name": "stderr" if item.get("name") == "stderr" else "stdout",
            }
        elif kind in ("execute_result", "display_data"):
            found = _bundle(item.get("data"), report, limits)
            if found is None:
                cell.outputs.append({"type": "text", "text": DROPPED})
                continue
            if found["type"] == "image":
                if len(found["data"]) > left:
                    report.drop(IMAGE_MIME)
                    cell.outputs.append(
                        {
                            "type": "text",
                            "text": "output removed: the picture does not "
                            "fit in the output limit of the cell "
                            f"(max_cell_output: {limits.max_cell_output} "
                            "characters)",
                        }
                    )
                    continue
                left -= len(found["data"])
                cell.outputs.append(found)
                continue
            if found["type"] != "text":
                cell.outputs.append(found)
                continue
            text, shown = found["text"], {"type": "text"}
        else:
            report.drop(f"output_type:{kind}")
            cell.outputs.append({"type": "text", "text": DROPPED})
            continue
        if left <= 0:
            cell.outputs.append(
                {
                    "type": "text",
                    "text": "output removed: the cell is over the limit "
                    f"max_cell_output of {limits.max_cell_output} characters",
                }
            )
            continue
        if len(text) > left:
            total = len(text)
            text = (
                text[:left] + f"\n[text shown {left} of {total} characters "
                f"(limit {limits.max_cell_output}, max_cell_output)]"
            )
            report.truncated += 1
            left = 0
        else:
            left -= len(text)
        cell.outputs.append({**shown, "text": text})


def _text(value: Any) -> str:
    if isinstance(value, list):
        return "".join(str(line) for line in value)
    return value if isinstance(value, str) else ""


def _bundle(
    data: Any, report: Report, limits: NotebookLimits
) -> dict[str, Any] | None:
    """The one output a mime bundle gives, or None when no kind we keep is
    in it. Every kind that is not kept is counted."""
    if not isinstance(data, dict):
        return None
    for mime in data:
        if mime not in (TABLE_MIME, CHART_MIME, IMAGE_MIME, "text/plain"):
            report.drop(mime)
    for mime, clean in ((TABLE_MIME, clean_table), (CHART_MIME, clean_chart)):
        value = data.get(mime)
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                value = None
        if isinstance(value, dict):
            shown = clean(value, limits)
            if shown is not None:
                return shown
    if IMAGE_MIME in data:
        return _picture(data[IMAGE_MIME], report)
    if "text/plain" in data:
        return {"type": "text", "text": _text(data["text/plain"])}
    return None


def _picture(value: Any, report: Report) -> dict[str, Any]:
    """A picture as it came, if it is the base64 of a PNG; else a note."""
    text = _text(value).replace(chr(10), "")
    try:
        picture = base64.b64decode(text, validate=True)
    except binascii.Error:
        picture = b""
    # a PNG is its signature and then the chunk IHDR (4 bytes of length, 4 of name)
    if not picture.startswith(PNG_SIGNATURE) or picture[12:16] != b"IHDR":
        report.drop(IMAGE_MIME)
        return {"type": "text", "text": NOT_A_PICTURE}
    return {"type": "image", "mime": IMAGE_MIME, "data": text}

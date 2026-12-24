"""
What a cell shows: plain data made from the value a cell produced.

The panel draws everything from this data itself (text, tables, charts),
so nothing a cell prints can add markup or script to a page. A list of dicts,
documents/models, or a pandas or polars DataFrame is shown as a table.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from beanie._cells import describe
from beanie.notebook._kernel.scrub import Scrubber, for_uri
from beanie.notebook._limits import LIMITS, NotebookLimits

Output = dict[str, Any]

# What keeps the login out of what a cell shows. It is set when the
# session gets its login and it works BEFORE every cut: a cut inside the
# password would leave its start.
_scrubber: Scrubber | None = None


def use_scrubber(uri: str | None, extra: Iterable[str] = ()) -> None:
    """Keep the connection string of this session (and its password, plus any
    extra secrets) out of every text this module cuts, or (None) stop doing so."""
    global _scrubber
    _scrubber = None if uri is None else for_uri(uri, extra=extra)


def current_scrubber() -> Scrubber | None:
    return _scrubber


BLOCK = re.compile(
    r"\n\[text shown \d+ of (?P<total>\d+) characters"
    r" \(limit \d+(?:, [a-z_]+)?\)\]\Z"
)
INLINE = re.compile(r" \[cut, (?P<total>\d+) characters\]\Z")


def cut(text: str, size: int) -> str:
    """The text cut at `size`, with a mark that says what was shown, the size
    it had and the limit (a limit never stays silent). A text that was cut
    before keeps the size it had at first, and is cut again only if what it
    shows is still over the limit."""
    if _scrubber is not None:
        text = _scrubber.text(text)
    found = BLOCK.search(text)
    body = text[: found.start()] if found else text
    total = int(found["total"]) if found else len(text)
    if len(body) <= size:
        return text
    return (
        body[:size]
        + f"\n[text shown {size} of {total} characters (limit {size})]"
    )


def cut_inline(text: str, size: int) -> str:
    """The same for a short value in a line (a cell, a label, a title)."""
    if _scrubber is not None:
        text = _scrubber.text(text)
    found = INLINE.search(text)
    body = text[: found.start()] if found else text
    total = int(found["total"]) if found else len(text)
    if len(body) <= size:
        return text
    return body[:size] + f" [cut, {total} characters]"


def cut_note(limit: int, unit: str = "characters") -> str:
    """The end of a stream that went over its limit."""
    return f"\n[more output was cut: limit {limit} {unit}]\n"


def _row(value: Any) -> Mapping[Any, Any] | None:
    """A document, a model or a mapping as a row, or None for anything else."""
    if isinstance(value, BaseModel):
        try:
            return value.model_dump(mode="python", by_alias=True)
        except Exception:  # a model that cannot dump is shown with repr
            return None
    if isinstance(value, Mapping):
        return value
    return None


def _library_of(value: Any) -> str:
    return type(value).__module__.split(".")[0]


def rows_of(
    value: Any, limit: int | None = None
) -> list[Mapping[Any, Any]] | None:
    """The rows of a list of mappings/models or a DataFrame; else None.

    `limit` takes only the first rows of a DataFrame (a table shown on a page
    needs no more); a list is checked up to `limit` when given.
    """
    if isinstance(value, list | tuple):
        if not value:
            return None
        sample = value if limit is None else value[:limit]
        mapped = [_row(item) for item in sample]
        if all(item is not None for item in mapped):
            return [item for item in mapped if item is not None]
        return None
    kind = _library_of(value)
    try:
        if (
            kind == "pandas"
            and hasattr(value, "to_dict")
            and hasattr(value, "head")
        ):
            frame = value if limit is None else value.head(limit)
            return list(frame.to_dict("records"))
        if (
            kind == "polars"
            and hasattr(value, "to_dicts")
            and hasattr(value, "head")
        ):
            frame = value if limit is None else value.head(limit)
            return list(frame.to_dicts())
    except Exception:  # a table object that cannot give rows is shown as text
        return None
    return None


def source_of(rows: Sequence[Any], *, single: bool) -> str:
    """The type of what a table shows, as a person would write it."""
    name = type(rows[0]).__name__ if rows else "dict"
    return name if single else f"list[{name}]"


def table_for(
    rows: Sequence[Any],
    *,
    single: bool = False,
    total: int | None = None,
    source: str | None = None,
    limits: NotebookLimits = LIMITS,
) -> Output | None:
    """A table for a list of documents, models or mappings, or None."""
    raw_shown = [_row(r) for r in rows[: limits.max_rows]]
    if not raw_shown or any(r is None for r in raw_shown):
        return None
    shown: list[Mapping[Any, Any]] = [r for r in raw_shown if r is not None]
    col_keys: list[tuple[Any, str]] = []
    seen: set[str] = set()
    for row in shown:
        if len(col_keys) >= limits.max_columns:
            break
        for key in row:
            name = key if isinstance(key, str) else str(key)
            if name not in seen:
                seen.add(name)
                col_keys.append((key, name))
                if len(col_keys) >= limits.max_columns:
                    break
    columns = [
        cut_inline(name, limits.max_column_name) for _, name in col_keys
    ]
    body = []
    for row in shown:
        line = []
        for raw_key, name in col_keys:
            if raw_key in row:
                raw_value = row[raw_key]
            elif raw_key is not name and name in row:
                raw_value = row[name]
            else:
                raw_value = None
            cell = describe(
                raw_value,
                table=True,
                short=limits.max_cell_text,
            )
            text = (
                _scrubber.text(cell.text)
                if _scrubber is not None
                else cell.text
            )
            full = (
                _scrubber.text(cell.full)
                if _scrubber is not None
                else cell.full
            )
            line.append(
                {
                    "kind": cell.kind,
                    "text": text,
                    "full": cut_inline(full, limits.max_cell_value)
                    if full
                    else "",
                }
            )
        body.append(line)
    count = len(rows) if total is None else total
    return {
        "type": "table",
        "columns": columns,
        "rows": body,
        "total": count,
        "truncated": count > len(shown),
        "source": source
        if source is not None
        else source_of(rows, single=single),
    }


def outputs_for(value: Any, limits: NotebookLimits = LIMITS) -> list[Output]:
    """What to show for the value of the last expression of a cell."""
    if value is None:
        return []
    if isinstance(value, BaseModel):
        table = table_for([value], single=True, limits=limits)
        if table is not None:
            return [table]
    else:
        rows = rows_of(value, limits.max_rows)
        if rows is not None:
            total = len(rows)
            with contextlib.suppress(Exception):
                total = len(value)
            source = (
                source_of(value, single=False)
                if isinstance(value, list | tuple)
                else "table"
            )
            table = table_for(rows, total=total, source=source, limits=limits)
            if table is not None:
                return [table]
    try:
        text = repr(value)
    except Exception as error:  # a broken __repr__ must not break the cell
        text = f"<{type(value).__name__}: repr failed: {error}>"
    return [{"type": "text", "text": cut(text, limits.max_text)}]

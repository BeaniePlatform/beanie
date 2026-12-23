"""The report of the sensitive fields of the registered models.

`sensitive_fields(models)` gives one row for each field marked `Sensitive[T]`
(a field of a nested model has its dotted path), and one row of kind `link`
for each link field whose target holds sensitive data, as deep as the links
go. A row holds names only, never a value. `render_report(rows, format)`
writes the rows as a table, JSON or CSV.

`Sensitive[T]` does not encrypt (docs/odm/sensitive.md), so `encrypted` is
False for it; it is True for a field with an `Encrypted(...)` marker.

Public entry points: `beanie.platform.introspection.sensitive_fields(models)`
and the command `beanie sensitive`; the admin page calls the same function.
"""

import csv
import io
import json
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from pydantic import BaseModel

from beanie._odm.fields.sensitive import (
    sensitive_fields as marked_fields,
)
from beanie._sensitive import (
    _UNKNOWN,
    _collection_of,
    _edges,
    holds_sensitive,
)
from beanie._structure import structure_fields
from beanie.exceptions import UsageError

__all__ = [
    "ReportFormat",
    "SensitiveField",
    "render_report",
    "sensitive_fields",
]


class ReportFormat(StrEnum):
    """How `render_report` writes the rows."""

    TABLE = "table"
    JSON = "json"
    CSV = "csv"


# the columns of the report: model, field, label, encrypted
_COLUMNS = ("model", "field", "label", "encrypted")
LINK_LABEL = "link to a model with sensitive data"


@dataclass(frozen=True, slots=True, kw_only=True)
class SensitiveField:
    """One line of the report.

    Only `model`, `field`, `label` and `encrypted` are written by the
    renderers; `collection` and `kind` are for Python code.

    :param model: the class name
    :param collection: the collection of the class
    :param field: the field, dotted through nested models
    :param label: the title of the field when the model gives one, else ""
    :param encrypted: whether the stored value is encrypted
    :param kind: "field" for a marked field, "link" for a link field whose
        target holds sensitive data
    """

    model: str
    collection: str
    field: str
    label: str
    encrypted: bool
    kind: str


def _title_of(model: type, path: str) -> str:
    """The title of the field that `path` ends at, looking into nested
    models, dataclasses and TypedDicts (only a pydantic field has a title)."""
    current: type | None = model
    title = ""
    for name in path.split("."):
        if current is None:
            return ""
        fields, _ = structure_fields(current)
        if name not in fields:
            return ""
        info = (
            current.model_fields.get(name)
            if issubclass(current, BaseModel)
            else None
        )
        title = (info.title or "") if info is not None else ""
        inner = [m for m in _edges(fields[name]) if isinstance(m, type)]
        current = inner[0] if inner else None
    return title


def sensitive_fields(
    models: Iterable[type[BaseModel]],
) -> list[SensitiveField]:
    """The rows for `models`, in the order of the models and of their
    fields."""
    rows: list[SensitiveField] = []
    for model in models:
        collection = _collection_of(model)
        own = marked_fields(model)
        for path, mark in own.items():
            rows.append(
                SensitiveField(
                    model=model.__name__,
                    collection=collection,
                    field=path,
                    label=_title_of(model, path),
                    encrypted=mark.marker is not None,
                    kind="field",
                )
            )
        for name, annotation in structure_fields(model)[0].items():
            if any(path.split(".")[0] == name for path in own):
                continue
            if any(_reaches(t) for t in _edges(annotation)):
                rows.append(
                    SensitiveField(
                        model=model.__name__,
                        collection=collection,
                        field=name,
                        label=_title_of(model, name),
                        encrypted=False,
                        kind="link",
                    )
                )
    return rows


def _reaches(target: object) -> bool:
    """Whether a part of an annotation leads to sensitive data. A part that
    cannot be read counts as sensitive (the safe answer). Only a structure
    (a model, a dataclass, a TypedDict) reaches here, `_edges` gives nothing
    else."""
    if target is _UNKNOWN:
        return True
    return isinstance(target, type) and holds_sensitive(
        cast("type[BaseModel]", target)
    )


def _cell(value: object) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _csv_cell(value: object) -> str:
    text = _cell(value)
    # a spreadsheet reads a cell that starts like this as a formula
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _shown(row: SensitiveField, column: str) -> object:
    if column == "label" and row.kind == "link":
        # a link row always says so, also when the field has a title
        return f"{row.label} ({LINK_LABEL})" if row.label else LINK_LABEL
    return getattr(row, column)


def render_report(
    rows: Iterable[SensitiveField],
    format: ReportFormat = ReportFormat.TABLE,
) -> str:
    """The rows as a table, JSON or CSV. :raises UsageError: a format that is
    not a `ReportFormat` member."""
    if not isinstance(format, ReportFormat):
        raise UsageError(
            f"report format must be a ReportFormat member, got {format!r}",
            hint="Pass ReportFormat.TABLE, ReportFormat.JSON or ReportFormat.CSV.",
        )
    found = list(rows)
    if format is ReportFormat.JSON:
        return (
            json.dumps(
                [{c: _shown(r, c) for c in _COLUMNS} for r in found], indent=2
            )
            + "\n"
        )
    if format is ReportFormat.CSV:
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(_COLUMNS)
        for row in found:
            writer.writerow([_csv_cell(_shown(row, c)) for c in _COLUMNS])
        return out.getvalue()
    if not found:
        return "No sensitive fields.\n"
    table = [[c.upper() for c in _COLUMNS]] + [
        [_cell(_shown(r, c)) for c in _COLUMNS] for r in found
    ]
    widths = [
        max(len(line[i]) for line in table) for i in range(len(_COLUMNS))
    ]
    lines = [
        "  ".join(
            c.ljust(w) for c, w in zip(line, widths, strict=True)
        ).rstrip()
        for line in table
    ]
    lines.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(lines) + "\n"

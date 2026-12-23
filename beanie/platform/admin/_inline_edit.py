"""
Saving changes made in place: the only way to change an existing document.

The page sends the changed fields of one or more documents as JSON, each with
the value it had when the page was read (as text) and, for a field the model
allows to be null, whether it is to be set to null (`null`). The answer has
one result per document: `saved` (with the notice the page shows after the
write), `unchanged`, `conflict` (someone else changed a field; nothing of
that document is written), `error` (a value cannot be read or may not be
changed, each error naming its field) or `missing`. A field sent with `force`
is written even if it changed in the meantime.
"""

from __future__ import annotations

import html
from collections.abc import Collection
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from beanie._cells import describe
from beanie._modes import Way
from beanie._odm.revision import revision_key_of
from beanie._odm.utils.error_text import public_parts
from beanie._rights import Right
from beanie.exceptions import (
    AccessError,
    BeanieError,
    ExpectedCountError,
    RevisionChangedError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import json_literal
from beanie.platform.admin._common import (
    INLINE_ROUTE,
    check_right,
    fetch_document,
)
from beanie.platform.admin._edit_pages import WRITE_ERRORS, EditPages
from beanie.platform.admin._editing import (
    Changes,
    FieldForm,
    apply_nested_changes,
    field_text,
    fields_for_edit,
    lines,
    nested_field_info,
    parse_changes,
    parse_field_change,
    resolve_path,
)
from beanie.platform.admin._models import Declared, id_types

MAX_DOCUMENTS = 100
MAX_FIELDS = 100


def refuse(text: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": text}, status_code=status)


def _field_error(
    field: str, path: str, message: str, hint: str
) -> dict[str, str]:
    return {"field": field, "path": path, "message": message, "hint": hint}


def _exception_field_error(problem: Exception) -> dict[str, str]:
    message, hint = (
        public_parts(problem)
        if isinstance(problem, BeanieError)
        else (describe_error(problem), None)
    )
    return _field_error(
        "",
        "",
        message,
        hint or "Check the change and try again.",
    )


def _model_field_errors(
    problems: list[str], known: Collection[str]
) -> list[dict[str, str]]:
    structured: list[dict[str, str]] = []
    for text in problems:
        place, sep, message = text.partition(": ")
        top = place.split(".", 1)[0]
        if (
            not sep
            or place == "the document"
            or (place not in known and top not in known)
        ):
            structured.append(
                _field_error(
                    "",
                    "",
                    message if sep else text,
                    "Check the document values against the model rules.",
                )
            )
        else:
            target = place if place in known else top
            structured.append(
                _field_error(
                    target,
                    place,
                    message,
                    f"Enter a valid value for {place}.",
                )
            )
    return structured


def _cell_html(value: Any, view: str) -> str:
    """Server-rendered escaped HTML fragment for a saved cell value."""
    cell = json_literal(value) if view == "json" else describe(value)
    shown = html.escape(cell.text, quote=True)
    return f'<span class="v cell-{cell.kind}" data-value>{shown}</span>'


class InlinePages:
    """The handler of the in place save, built on the edit pages."""

    def __init__(self, pages: EditPages) -> None:
        self.pages = pages

    async def save(self, request: Request, collection: str) -> Any:
        pages = self.pages
        service, refusal = await pages.open_collection(request, collection)
        if service is None:
            return refusal
        refused = check_right(service, collection, Right.EDIT)
        if refused is not None:
            return refuse(refused, 403)
        try:
            body = await request.json()
        except ValueError:
            return refuse("The request is not JSON.")
        items = body.get("documents") if isinstance(body, dict) else None
        if (
            not isinstance(items, list)
            or not items
            or len(items) > MAX_DOCUMENTS
        ):
            return refuse(
                f"Send 1 to {MAX_DOCUMENTS} documents with their changes."
            )
        view = str(body.get("view", "")) if isinstance(body, dict) else ""
        results = [
            await self.one(service, collection, item, view=view)
            for item in items
        ]
        return JSONResponse({"results": results})

    async def one(
        self,
        service: DataService,
        collection: str,
        item: Any,
        *,
        view: str = "",
    ) -> dict[str, Any]:
        """The result of one document of the request."""
        if not isinstance(item, dict):
            return {
                "id": "",
                "status": "error",
                "errors": ["Not a document."],
                "field_errors": [
                    _field_error(
                        "",
                        "",
                        "Not a document.",
                        "Send each document entry as a JSON object.",
                    )
                ],
            }
        doc_id = str(item.get("id", ""))
        fields = item.get("fields")
        if not isinstance(fields, list) or not 0 < len(fields) <= MAX_FIELDS:
            return self.result(
                doc_id,
                "error",
                errors=["No fields to save."],
                field_errors=[
                    _field_error(
                        "",
                        "",
                        "No fields to save.",
                        f"Send between 1 and {MAX_FIELDS} field changes.",
                    )
                ],
            )
        try:
            document = await fetch_document(service, collection, doc_id)
        except (AccessError, PyMongoError, ValueError) as problem:
            return self.result(
                doc_id,
                "error",
                errors=[describe_error(problem)],
                field_errors=[_exception_field_error(problem)],
            )
        if document is None:
            return self.result(doc_id, "missing")
        return await self.change(
            service, collection, doc_id, document, fields, view=view
        )

    @staticmethod
    def result(doc_id: str, status: str, **more: Any) -> dict[str, Any]:
        return {"id": doc_id, "status": status, **more}

    async def change(
        self,
        service: DataService,
        collection: str,
        doc_id: str,
        document: dict[str, Any],
        fields: list[Any],
        *,
        view: str = "",
    ) -> dict[str, Any]:
        pages = self.pages
        locked, omit = pages.limits(collection, document)
        declared = pages.declared(collection, document)
        model_view = pages.state.models.view(collection)
        ids = id_types(pages.state.models.views)
        rows = {
            row.name: row
            for row in fields_for_edit(document, locked, omit, declared)
        }
        form: dict[str, str] = {}
        nested_pending: list[
            tuple[FieldForm, Any, str, bool, Declared | None]
        ] = []
        sent_names: list[str] = []
        errors: list[str] = []
        field_errors: list[dict[str, str]] = []
        conflicts: list[dict[str, str | bool]] = []
        for sent in fields:
            if not isinstance(sent, dict):
                errors.append("a field entry must be an object")
                field_errors.append(
                    _field_error(
                        "",
                        "",
                        "a field entry must be an object",
                        "Send each field change as a JSON object.",
                    )
                )
                continue
            name = str(sent.get("name", ""))
            sent_names.append(name)
            nested_info: tuple[FieldForm, Any, Declared | None] | None = None
            if "." in name:
                nested_info = nested_field_info(
                    document, name, locked, omit, model_view, ids
                )
                row = nested_info[0] if nested_info is not None else None
            else:
                row = rows.get(name)
            if row is None or row.widget == "locked":
                errors.append(f"{name}: this field cannot be changed here")
                field_errors.append(
                    _field_error(
                        name,
                        name,
                        "this field cannot be changed here",
                        "This field is read-only or not editable inline.",
                    )
                )
                continue
            old = str(sent.get("old", ""))
            old_null = sent.get("old_null")
            null_changed = old_null is not None and bool(old_null) != bool(
                row.null
            )
            if (
                lines(row.value) != lines(old) or null_changed
            ) and not sent.get("force"):
                conflicts.append(
                    {"name": name, "current": row.value, "null": row.null}
                )
                continue
            if nested_info is not None:
                nested_pending.append(
                    (
                        nested_info[0],
                        nested_info[1],
                        str(sent.get("new", "")),
                        row.nullable and sent.get("null") is True,
                        nested_info[2],
                    )
                )
            else:
                form[f"f_{name}"] = str(sent.get("new", ""))
                if sent.get("null") is True:
                    form[f"null_{name}"] = "on"
        unique_names = list(dict.fromkeys(sent_names))
        for a in unique_names:
            for b in unique_names:
                if b.startswith(a + "."):
                    msg = f"cannot edit both '{a}' and '{b}' in the same save"
                    errors.append(f"{a}: {msg}")
                    field_errors.append(
                        _field_error(
                            a,
                            a,
                            msg,
                            "Save or undo nested edits before editing the parent object or list.",
                        )
                    )
        if conflicts:
            return self.result(
                doc_id, "conflict", conflicts=conflicts, errors=errors
            )
        changes = parse_changes(document, form, locked, omit, declared)
        for nested_row, original_val, new_raw, ticked, meta in nested_pending:
            parse_field_change(
                nested_row, original_val, new_raw, ticked, meta, changes
            )
        errors += changes.errors
        field_errors += changes.field_errors
        if not errors:
            problems = pages.model_problems(collection, document, changes)
            errors = problems
            field_errors = _model_field_errors(
                problems, {*rows, *unique_names}
            )
        if errors:
            return self.result(
                doc_id, "error", errors=errors, field_errors=field_errors
            )
        if changes.empty():
            return self.result(doc_id, "unchanged")
        return await self.write(
            service, collection, doc_id, document, changes, view=view
        )

    def _revision_of(
        self, collection: str, document: dict[str, Any]
    ) -> str | None:
        model_view = self.pages.state.models.view(collection)
        rev_key = (
            revision_key_of(model_view.model_of(document))
            if model_view is not None
            else ""
        )
        value = document.get(rev_key)
        return field_text(value) if value is not None else None

    async def write(
        self,
        service: DataService,
        collection: str,
        doc_id: str,
        document: dict[str, Any],
        changes: Changes,
        *,
        view: str = "",
    ) -> dict[str, Any]:
        try:
            await self.pages.write_edit(
                service, collection, document, changes.set
            )
        except (ExpectedCountError, RevisionChangedError):
            return await self.raced(service, collection, doc_id, changes)
        except WRITE_ERRORS as problem:
            return self.result(
                doc_id,
                "error",
                errors=[describe_error(problem)],
                field_errors=[_exception_field_error(problem)],
            )
        after = await fetch_document(service, collection, doc_id)
        saved = (
            after
            if after is not None
            else apply_nested_changes(document, changes.set)
        )
        locked, omit = self.pages.limits(collection, saved)
        declared = self.pages.declared(collection, saved)
        model_view = self.pages.state.models.view(collection)
        ids = id_types(self.pages.state.models.views)
        after_rows = {
            row.name: row
            for row in fields_for_edit(saved, locked, omit, declared)
        }
        rev = self._revision_of(collection, saved)
        values: dict[str, dict[str, Any]] = {}
        ancestors: dict[str, dict[str, Any]] = {}
        for name in changes.set:
            if "." in name:
                _, val = resolve_path(saved, name)
                info = nested_field_info(
                    saved, name, locked, omit, model_view, ids
                )
                row = info[0] if info is not None else None
                parts = name.split(".")
                for depth in range(1, len(parts)):
                    anc = ".".join(parts[:depth])
                    if anc not in ancestors and anc not in changes.set:
                        found_anc, anc_val = resolve_path(saved, anc)
                        if found_anc:
                            ancestors[anc] = {
                                "old": field_text(anc_val),
                                "null": anc_val is None,
                            }
            else:
                val = saved.get(name)
                row = after_rows.get(name)
            cell = describe(val)
            values[name] = {
                "old": row.value if row is not None else field_text(val),
                "null": row.null if row is not None else val is None,
                "text": cell.text,
                "kind": cell.kind,
                "full": cell.full,
                "rev": rev,
                "html": _cell_html(val, view),
            }
        notice = self.pages.flash(service, collection, "saved", Way.OBJECT)
        flash = notice[0][1]
        extra: dict[str, Any] = {"ancestors": ancestors} if ancestors else {}
        return self.result(
            doc_id,
            "saved",
            flash=flash,
            values=values,
            **extra,
        )

    async def raced(
        self,
        service: DataService,
        collection: str,
        doc_id: str,
        changes: Changes,
    ) -> dict[str, Any]:
        """Someone wrote between the read and the write: say what is there."""
        try:
            now = await fetch_document(service, collection, doc_id)
        except (AccessError, PyMongoError, ValueError):
            now = None
        if now is None:
            return self.result(doc_id, "missing")
        conflicts: list[dict[str, Any]] = []
        for n in changes.set:
            if "." in n:
                found, val = resolve_path(now, n)
                conflicts.append(
                    {
                        "name": n,
                        "current": field_text(val) if found else "",
                        "null": found and val is None,
                    }
                )
            else:
                conflicts.append(
                    {
                        "name": n,
                        "current": field_text(now.get(n)),
                        "null": n in now and now[n] is None,
                    }
                )
        return self.result(doc_id, "conflict", conflicts=conflicts)


def add_inline_routes(app: FastAPI, pages: EditPages) -> None:
    app.post(INLINE_ROUTE, response_model=None)(InlinePages(pages).save)

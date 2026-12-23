"""
The notebook pages: a list of notebooks, and cells you write and run.

A notebook is code execution with database access. In local mode it runs as a
child process using the dedicated login (`notebook_uri`); in container mode it
runs in an isolated container and is gated by the `Right.NOTEBOOK` right (see
`_features.notebook_off`). Every cell run is written to the edit log before
the code starts: who, when and a hash of the code.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from starlette.datastructures import UploadFile

import beanie
from beanie._modes import NotebookMode, RunMode
from beanie._rights import Right
from beanie.exceptions import (
    AccessError,
    CellNotFoundError,
    JournalError,
    NotebookBusyError,
    NotebookError,
)
from beanie.exceptions._error_code import code_of
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access import describe_error
from beanie.platform.admin._browse import (
    field_completion_items,
    highlight_python,
)
from beanie.platform.admin._common import (
    Render,
    link,
    who,
)
from beanie.platform.admin._features import feature_off, notebook_off
from beanie.platform.admin._notebook_models import (
    notebook_models,
    skipped_main_models,
)
from beanie.platform.admin._notebook_rights import (
    NotebookReadiness,
    notebook_readiness,
)
from beanie.platform.admin._notebooks import Notebook, NotebookShelf
from beanie.platform.admin._security import SCOPE_PRINCIPAL

WORST_CASE = "This is code execution with the rights of the panel."

NOTEBOOK_MODEL_METHODS: tuple[dict[str, str], ...] = (
    {"label": "find", "kind": "fn", "detail": "(*args) -> FindMany"},
    {
        "label": "find_one",
        "kind": "fn",
        "detail": "(*args) -> Document | None",
    },
    {
        "label": "get",
        "kind": "fn",
        "detail": "(document_id) -> Document | None",
    },
    {"label": "count", "kind": "fn", "detail": "() -> int"},
    {
        "label": "aggregate",
        "kind": "fn",
        "detail": "(pipeline) -> AggregationQuery",
    },
    {"label": "frame", "kind": "fn", "detail": "() -> Frame"},
    {"label": "insert", "kind": "fn", "detail": "() -> Document"},
    {"label": "group_by", "kind": "fn", "detail": "(*fields) -> GroupedFrame"},
    {"label": "agg", "kind": "fn", "detail": "(**metrics) -> Frame"},
    {"label": "sort", "kind": "fn", "detail": "(*fields) -> Query"},
    {"label": "limit", "kind": "fn", "detail": "(n: int) -> Query"},
    {"label": "to_list", "kind": "fn", "detail": "(length=None) -> list"},
)

NOTEBOOK_HELPERS: dict[str, list[dict[str, str]]] = {
    "agg": [
        {"label": "Sum", "kind": "acc", "detail": "Sum(field)"},
        {"label": "Avg", "kind": "acc", "detail": "Avg(field)"},
        {"label": "Count", "kind": "acc", "detail": "Count()"},
        {"label": "Min", "kind": "acc", "detail": "Min(field)"},
        {"label": "Max", "kind": "acc", "detail": "Max(field)"},
        {"label": "First", "kind": "acc", "detail": "First(field)"},
        {"label": "Last", "kind": "acc", "detail": "Last(field)"},
    ],
    "chart": [
        {
            "label": "bar",
            "kind": "fn",
            "detail": "(data, x, y, *, color=None, stack=None, title=None)",
        },
        {
            "label": "barh",
            "kind": "fn",
            "detail": "(data, x, y, *, color=None, stack=None, title=None)",
        },
        {
            "label": "line",
            "kind": "fn",
            "detail": "(data, x, y, *, color=None, title=None)",
        },
        {
            "label": "area",
            "kind": "fn",
            "detail": "(data, x, y, *, color=None, stack=None, title=None)",
        },
        {
            "label": "scatter",
            "kind": "fn",
            "detail": "(data, x, y, *, color=None, size=None, title=None)",
        },
        {
            "label": "histogram",
            "kind": "fn",
            "detail": "(data, x, *, bins=20, title=None)",
        },
        {
            "label": "heatmap",
            "kind": "fn",
            "detail": "(data, x, y, value, *, title=None)",
        },
    ],
}

NOTEBOOK_GLOBALS: tuple[dict[str, str], ...] = (
    {"label": "Frame", "kind": "model", "detail": "Analytical dataframe"},
    {"label": "agg", "kind": "model", "detail": "Aggregation helpers"},
    {"label": "chart", "kind": "model", "detail": "Beanie charts module"},
    {"label": "client", "kind": "var", "detail": "AsyncMongoClient"},
    {"label": "db", "kind": "var", "detail": "AsyncDatabase"},
)

NOTEBOOK_KEYWORDS: tuple[dict[str, str], ...] = (
    {"label": "await", "kind": "kw", "detail": "keyword"},
    {"label": "async", "kind": "kw", "detail": "keyword"},
    {"label": "for", "kind": "kw", "detail": "keyword"},
    {"label": "in", "kind": "kw", "detail": "keyword"},
    {"label": "if", "kind": "kw", "detail": "keyword"},
    {"label": "else", "kind": "kw", "detail": "keyword"},
    {"label": "return", "kind": "kw", "detail": "keyword"},
    {"label": "import", "kind": "kw", "detail": "keyword"},
    {"label": "from", "kind": "kw", "detail": "keyword"},
)


def notebook_completions(state: Any, policy: Any) -> dict[str, Any]:
    """Symbol catalog for Notebook code cell autocomplete."""
    allowed = set(notebook_models(state, policy=policy, importable_only=True))
    models: dict[str, list[dict[str, str]]] = {}
    catalog = getattr(state, "models", None)
    views = getattr(catalog, "views", {}) if catalog is not None else {}
    for view in views.values():
        if policy is not None and Right.READ not in policy.rights_of(
            view.collection
        ):
            continue
        schema_items = field_completion_items(view.schema.root)
        by_name = {item["label"]: item for item in schema_items}
        for cls in (view.model, *view.classes.values()):
            if cls not in allowed:
                continue
            entries: list[dict[str, str]] = []
            seen: set[str] = set()
            for name in cls.model_fields:
                if name in seen:
                    continue
                seen.add(name)
                if name in by_name:
                    entries.append(by_name[name])
                else:
                    entries.append(
                        {"label": name, "kind": "field", "detail": "any"}
                    )
            for item in schema_items:
                if item["label"] not in seen:
                    seen.add(item["label"])
                    entries.append(item)
            models[cls.__name__] = entries
    return {
        "context": "python",
        "models": models,
        "model_methods": list(NOTEBOOK_MODEL_METHODS),
        "helpers": NOTEBOOK_HELPERS,
        "globals": list(NOTEBOOK_GLOBALS),
        "keywords": list(NOTEBOOK_KEYWORDS),
    }


def size_text(size: int) -> str:
    """A size in the words of the notices: whole megabytes, else bytes."""
    megabyte = 1024 * 1024
    return (
        f"{size // megabyte} MB" if size % megabyte == 0 else f"{size} bytes"
    )


def notices(limits: NotebookLimits) -> dict[str, str]:
    """The notices by the code in an address."""
    return {
        "restarted": "Restarted: the variables are gone.",
        "notebooks": f"You can have {limits.max_notebooks} notebooks; "
        "delete one first.",
        "cells": f"A notebook has at most {limits.max_cells} cells.",
        "busy": "That cell is running; stop it first.",
        "imported": "Imported.",
        "format": "This file is not a notebook of format 4 (nbformat 4).",
        "file": "The file is too big: it is over "
        f"{size_text(limits.max_file_compressed)} compressed "
        "(max_file_compressed).",
        "upload": "The file is over the upload limit, max_upload is "
        f"{size_text(limits.max_upload)}.",
        "code": f"A cell has more than {limits.max_code} characters (max_code).",
        "error": "The notebook could not do that.",
        "conflict": "The notebook was changed in another browser: reload "
        "it to see that change. Your last change was not saved.",
        "notebook_size": "The notebook was not saved: it is over "
        f"{size_text(limits.max_file_compressed)} compressed "
        "(max_file_compressed). Clear some results or export it.",
        "notebook_stored": "The stored notebook cannot be read.",
        "notebook_write": "The notebook could not be written or deleted: "
        "check the folder of the notebooks.",
        "notebook_read": "A stored notebook could not be read: check the "
        "rights of the folder of the notebooks.",
        "database": "The database of the panel cannot be reached, so the "
        "notebook was not saved.",
        "notebook_name": "The notebook was not stored: the name of the owner "
        "or the id of the notebook cannot be a file name.",
        "right": "You no longer have the right to use notebooks. Ask an "
        "administrator for it.",
        "rights": "The rights of your role could not be read. Try again in a "
        "moment; if it stays, ask an administrator.",
        "login": "The login of the notebook cannot be used: it could not be "
        "read or it is not safe. Try again in a moment; if it stays, ask an "
        "administrator.",
        "journal": "The edit log cannot be written, so the notebook was not "
        "started. Fix the edit log, then start it again.",
    }


# what the import changed, by the field of its report: the words of the notice
CHANGES = {
    "removed": "outputs removed",
    "truncated": "outputs cut",
    "title_cut": "title cut",
    "skipped_cells": "items of the file that are not cells skipped",
    "skipped_outputs": "items that are not outputs skipped",
    "errors_replaced": "errors replaced (a cell keeps one)",
}
CHANGED = "imported:"


def changes_of(report: Any) -> dict[str, int]:
    """The counts of the report that are not zero, by the name of CHANGES."""
    counts = {
        "removed": sum(report.dropped.values()),
        "truncated": report.truncated,
        "title_cut": report.title_cut,
        "skipped_cells": report.skipped_cells,
        "skipped_outputs": report.skipped_outputs,
        "errors_replaced": report.errors_replaced,
    }
    return {name: number for name, number in counts.items() if number}


def _plain_number(text: str) -> bool:
    """Plain ASCII digits and no more than nine of them: the code of the
    notice comes from an address that anybody can write."""
    return text.isascii() and text.isdigit() and len(text) <= 9


def say(code: str | None, limits: NotebookLimits) -> str | None:
    """The notice for a code in an address; anything else says nothing. A
    code that starts with `imported:` carries the counts of what the import
    changed, as name=number pairs; only the names of CHANGES are read."""
    if code and code.startswith(CHANGED):
        found = []
        for pair in code[len(CHANGED) :].split(","):
            name, _, number = pair.partition("=")
            if name in CHANGES and _plain_number(number):
                found.append(f"{CHANGES[name]}: {int(number)}")
        if found:
            return "Imported. Changed by the import: " + "; ".join(found) + "."
        return notices(limits)["imported"]
    return notices(limits).get(code or "")


def file_name(title: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", title).strip("-")
    return (stem or "notebook") + ".ipynb"


class NotebookPages:
    """The handlers of these pages, one method each."""

    def __init__(self, state: Any, render: Render, run: RunMode) -> None:
        self.state = state
        self.render = render
        self.run = run
        self.importing = 0  # imports of a notebook file that run now
        self.container = (
            getattr(state, "notebook_mode", NotebookMode.OFF)
            is NotebookMode.CONTAINER
        )

    async def refuse(self, request: Request) -> HTMLResponse | None:
        """The page to show instead when this person may not use notebooks."""
        off = notebook_off(
            self.state, self.run, request.scope.get(SCOPE_PRINCIPAL)
        )
        if off is None:
            return None
        return await feature_off(self.render, request, off)

    def target(self, request: Request, path: str, **params: str) -> str:
        return link(request, path, list(params.items()))

    async def book_of(
        self, request: Request, notebook_id: str
    ) -> tuple[Notebook | None, HTMLResponse | RedirectResponse | None]:
        refusal = await self.refuse(request)
        if refusal is not None:
            return None, refusal
        books: NotebookShelf = self.state.notebooks
        await books.reap()
        try:
            await books.load_owner(who(request))
        except NotebookError as error:
            return None, RedirectResponse(
                self.target(request, "/notebook", flash=code_of(error)),
                status_code=303,
            )
        book = books.find(who(request), notebook_id)
        if book is None:
            return None, await self.render(
                request,
                "error.html",
                status=404,
                heading="There is no such notebook",
                message="It may have been deleted.",
                back=link(request, "/notebook"),
                back_text="Back to the notebooks",
            )
        policy = self.state._policy(request.scope.get(SCOPE_PRINCIPAL))
        books.hide_unreadable(
            book, lambda name: Right.READ in policy.rights_of(name)
        )
        return book, None

    async def stored(self, book: Notebook) -> str | None:
        """Write the notebook to its store. The code of a refusal (a change
        made elsewhere, a file over the limit) or None."""
        try:
            await self.state.notebooks.save(book)
        except NotebookError as error:
            return code_of(error)
        return None

    def kernel_of(self, book: Notebook) -> str:
        if book.running is not None:
            return "kernel busy"
        return (
            "kernel ready"
            if book.started
            else "kernel starts with the first cell"
        )

    async def _readiness(self, request: Request) -> NotebookReadiness:
        return await notebook_readiness(self.state, self.run, who(request))

    def context(
        self,
        request: Request,
        book: Notebook,
        *,
        readiness: NotebookReadiness | None = None,
    ) -> dict[str, Any]:
        policy = self.state._policy(request.scope.get(SCOPE_PRINCIPAL))
        ready_models = (
            list(book.models)
            if book.models
            else [
                cls.__name__
                for cls in notebook_models(
                    self.state, policy=policy, importable_only=True
                )
            ]
        )
        skipped_models = skipped_main_models(self.state, policy=policy)
        return {
            "nb": book,
            "books": self.state.notebooks.of(who(request)),
            "create_url": link(request, "/notebook"),
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "beanie_version": beanie.__version__,
            "kernel": self.kernel_of(book),
            "logged": True,
            "worst_case": WORST_CASE,
            "container": self.container,
            "readiness": readiness or NotebookReadiness(ready=True),
            "run_state": book.running,
            "export_url": link(request, f"/notebook/{book.id}/export.ipynb"),
            "max_code": self.state.notebook_limits.max_code,
            "ready_models": ready_models,
            "skipped_models": skipped_models,
            "completions_json": json.dumps(
                notebook_completions(self.state, policy)
            ),
            "highlight_python": highlight_python,
        }

    async def notebooks_page(
        self, request: Request, flash: str | None = None
    ) -> Any:
        refusal = await self.refuse(request)
        if refusal is not None:
            return refusal
        books: NotebookShelf = self.state.notebooks
        await books.reap()
        try:
            await books.load_owner(who(request))
        except NotebookError as error:
            flash = flash or code_of(error)
        readiness = await self._readiness(request)
        mine = books.of(who(request))
        if not mine and flash is None and readiness.ready:
            try:
                book = books.create(who(request), "")
                await books.save(book)
            except (NotebookError, CellNotFoundError) as error:
                return RedirectResponse(
                    self.target(
                        request,
                        "/notebook",
                        flash=code_of(error),
                    ),
                    status_code=303,
                )
            return RedirectResponse(
                link(request, f"/notebook/{book.id}"), status_code=303
            )
        runner = await books.state(who(request))
        return await self.render(
            request,
            "notebooks.html",
            tab="notebook",
            runner=runner,
            readiness=readiness,
            books=mine,
            broken=books.broken(who(request)),
            logged=True,
            worst_case=WORST_CASE,
            container=self.container,
            flash=say(flash, self.state.notebook_limits),
            create_url=link(request, "/notebook"),
            import_url=link(request, "/notebook/import"),
        )

    async def create(
        self, request: Request, title: str = Form(""), code: str = Form("")
    ) -> Any:
        refusal = await self.refuse(request)
        if refusal is not None:
            return refusal
        readiness = await self._readiness(request)
        if not readiness.ready:
            return RedirectResponse(
                self.target(request, "/notebook", flash="login"),
                status_code=303,
            )
        books: NotebookShelf = self.state.notebooks
        owner = who(request)
        await books.load_owner(owner)
        try:
            book = books.create(owner, title)
            if code:
                book.set_code(book.cells[0].id, code)
            await books.save(book)
        except (NotebookError, CellNotFoundError) as error:
            return RedirectResponse(
                self.target(request, "/notebook", flash=code_of(error)),
                status_code=303,
            )
        return RedirectResponse(
            link(request, f"/notebook/{book.id}"), status_code=303
        )

    async def import_file(self, request: Request) -> Any:
        # the right to use notebooks is checked first: the body of the file is
        # read only for a person who has it
        refusal = await self.refuse(request)
        if refusal is not None:
            return refusal
        if (
            self.importing
            >= self.state.notebook_limits.notebook_import_parallel
        ):
            return await self.render(
                request,
                "error.html",
                status=503,
                heading="Import busy",
                message="Other notebooks are being imported now: import busy, "
                "try again in a moment.",
            )
        self.importing += 1
        try:
            return await self._import(request)
        finally:
            self.importing -= 1

    async def _import(self, request: Request) -> Any:
        limits = self.state.notebook_limits
        form = await request.form()
        try:
            upload = form.get("file")
            raw = (
                await upload.read(limits.max_upload + 1)
                if isinstance(upload, UploadFile)
                else b""
            )
        finally:
            await form.close()
        if len(raw) > limits.max_upload:
            return RedirectResponse(
                self.target(request, "/notebook", flash="upload"),
                status_code=303,
            )
        books: NotebookShelf = self.state.notebooks
        owner = who(request)
        await books.load_owner(owner)
        try:
            book, report = books.import_ipynb(owner, raw)
            await books.save(book)
        except (NotebookError, CellNotFoundError) as error:
            return RedirectResponse(
                self.target(request, "/notebook", flash=code_of(error)),
                status_code=303,
            )
        changed = changes_of(report)
        flash = (
            CHANGED
            + ",".join(f"{name}={number}" for name, number in changed.items())
            if changed
            else "imported"
        )
        return RedirectResponse(
            self.target(request, f"/notebook/{book.id}", flash=flash),
            status_code=303,
        )

    async def notebook_page(
        self, request: Request, notebook_id: str, flash: str | None = None
    ) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        readiness = await self._readiness(request)
        return await self.render(
            request,
            "notebook.html",
            tab="notebook",
            flash=say(flash, self.state.notebook_limits),
            **self.context(request, book, readiness=readiness),
        )

    async def delete(self, request: Request, notebook_id: str) -> Any:
        refusal = await self.refuse(request)
        if refusal is not None:
            return refusal
        books: NotebookShelf = self.state.notebooks
        owner = who(request)
        try:
            await books.load_owner(owner)
        except NotebookError as error:
            return RedirectResponse(
                self.target(request, "/notebook", flash=code_of(error)),
                status_code=303,
            )
        unreadable = any(
            item.id == notebook_id for item in books.broken(owner)
        )
        if not unreadable:
            book, refused = await self.book_of(request, notebook_id)
            if book is None:
                return refused
        try:
            await self.state.notebooks.delete(who(request), notebook_id)
        except NotebookError as error:
            return RedirectResponse(
                self.target(request, "/notebook", flash=code_of(error)),
                status_code=303,
            )
        return RedirectResponse(link(request, "/notebook"), status_code=303)

    async def add_cell(
        self,
        request: Request,
        notebook_id: str,
        after: str = Form(""),
        kind: str = Form("code"),
    ) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        flash = ""
        try:
            book.add_cell(after or None, kind)
            flash = await self.stored(book) or ""
        except (NotebookError, CellNotFoundError) as error:
            flash = code_of(error)
        return RedirectResponse(
            self.target(request, f"/notebook/{book.id}", flash=flash)
            if flash
            else link(request, f"/notebook/{book.id}"),
            status_code=303,
        )

    async def delete_cell(
        self, request: Request, notebook_id: str, cell_id: str
    ) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        flash = ""
        try:
            book.remove_cell(cell_id)
            flash = await self.stored(book) or ""
        except (NotebookError, CellNotFoundError) as error:
            flash = code_of(error)
        return RedirectResponse(
            self.target(request, f"/notebook/{book.id}", flash=flash)
            if flash
            else link(request, f"/notebook/{book.id}"),
            status_code=303,
        )

    async def save_code(
        self,
        request: Request,
        notebook_id: str,
        cell_id: str,
        code: str = Form(""),
    ) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        if book.running == cell_id:
            busy = NotebookBusyError(
                "this cell is running",
                hint="Wait for the cell to finish, or stop it.",
            )
            return PlainTextResponse(describe_error(busy), status_code=409)
        try:
            book.set_code(cell_id, code)
            await self.state.notebooks.save(book)
        except (NotebookError, CellNotFoundError) as error:
            return PlainTextResponse(describe_error(error), status_code=400)
        return HTMLResponse("", status_code=204)

    async def run_cell(
        self,
        request: Request,
        notebook_id: str,
        cell_id: str,
        code: str = Form(""),
    ) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        readiness = await self._readiness(request)
        if not readiness.ready:
            return PlainTextResponse(
                readiness.reason or "Notebook setup is required.",
                status_code=400,
            )
        known = book.cell(cell_id)
        if known is not None and known.kind != "code":
            return PlainTextResponse(
                "a text cell is written, not run", status_code=400
            )
        try:
            cell = book.set_code(cell_id, code)
            await self.state.notebooks.save(book)
        except (NotebookError, CellNotFoundError) as error:
            return PlainTextResponse(describe_error(error), status_code=400)
        if book.running is not None:
            busy = NotebookBusyError(
                "another cell of this notebook is running",
                hint="Wait for the other cell, or stop it.",
            )
            return PlainTextResponse(describe_error(busy), status_code=409)
        if (
            await self.state.ensure(request) is None
            or self.state.journal is None
        ):
            return PlainTextResponse(
                "the database cannot be reached", status_code=503
            )
        journal = self.state.journal
        try:
            entry = await journal.begin(
                action="notebook.run",
                collection="",
                doc_ids=[],
                detail={
                    "notebook": book.id,
                    "cell": cell_id,
                    "sha256": hashlib.sha256(code.encode()).hexdigest(),
                    "chars": len(code),
                },
                user=who(request),
            )
        except JournalError as error:
            cell.status = "error"
            cell.outputs = []
            cell.error = None
            cell.note = describe_error(error)
            return await self.render(
                request,
                "_cell.html",
                fragment=True,
                cell=cell,
                **self.context(request, book),
            )
        books: NotebookShelf = self.state.notebooks
        finished = False
        failure_name: str | None = None
        try:
            if book.running is not None:
                busy = NotebookBusyError(
                    "another cell of this notebook is running",
                    hint="Wait for the other cell, or stop it.",
                )
                failure_name = type(busy).__name__
                return PlainTextResponse(describe_error(busy), status_code=409)
            try:
                await book.run(cell_id, code=code)
            except (NotebookError, AccessError, CellNotFoundError) as error:
                cell.status = "error"
                cell.note = describe_error(error)
            try:
                await books.save(book)  # the result, when the policy allows it
            except NotebookError as error:
                cell.unsaved = describe_error(error)
            await journal.finish(
                entry,
                ok=cell.status == "ok",
                affected=0,
                error=None if cell.status == "ok" else cell.status,
            )
            finished = True
        except BaseException as error:
            failure_name = type(error).__name__
            raise
        finally:
            if not finished:
                await journal.finish(
                    entry,
                    ok=False,
                    affected=0,
                    error=failure_name or "error",
                )
        return await self.render(
            request,
            "_cell.html",
            fragment=True,
            cell=cell,
            **self.context(request, book),
        )

    async def output_switch(
        self,
        request: Request,
        notebook_id: str,
        keep: str = Form(""),
    ) -> Any:
        """Store the results of the cells of this notebook, or not."""
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        book.keep_output = keep == "on"
        flash = await self.stored(book) or ""
        return RedirectResponse(
            self.target(request, f"/notebook/{book.id}", flash=flash)
            if flash
            else link(request, f"/notebook/{book.id}"),
            status_code=303,
        )

    async def stop(self, request: Request, notebook_id: str) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        await book.stop()
        return RedirectResponse(
            link(request, f"/notebook/{book.id}"), status_code=303
        )

    async def restart(self, request: Request, notebook_id: str) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        if book.running is not None:
            await book.stop()
        await book.restart()
        return RedirectResponse(
            self.target(
                request,
                f"/notebook/{book.id}",
                flash="restarted",
            ),
            status_code=303,
        )

    async def export(self, request: Request, notebook_id: str) -> Any:
        book, refusal = await self.book_of(request, notebook_id)
        if book is None:
            return refusal
        return JSONResponse(
            book.export(),
            headers={
                "content-disposition": f'attachment; filename="{file_name(book.title)}"'
            },
        )


def add_notebook_routes(
    app: FastAPI, state: Any, render: Render, run: RunMode
) -> None:
    pages = NotebookPages(state, render, run)
    app.get("/notebook", response_class=HTMLResponse, response_model=None)(
        pages.notebooks_page
    )
    app.post("/notebook", response_class=HTMLResponse, response_model=None)(
        pages.create
    )
    app.post(
        "/notebook/import", response_class=HTMLResponse, response_model=None
    )(pages.import_file)
    app.get(
        "/notebook/{notebook_id}",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.notebook_page)
    app.post(
        "/notebook/{notebook_id}/delete",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.delete)
    app.post(
        "/notebook/{notebook_id}/cells",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.add_cell)
    app.post(
        "/notebook/{notebook_id}/cells/{cell_id}/delete",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.delete_cell)
    app.post(
        "/notebook/{notebook_id}/cells/{cell_id}/code",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.save_code)
    app.post(
        "/notebook/{notebook_id}/cells/{cell_id}/run",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.run_cell)
    app.post(
        "/notebook/{notebook_id}/output",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.output_switch)
    app.post(
        "/notebook/{notebook_id}/stop",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.stop)
    app.post(
        "/notebook/{notebook_id}/restart",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.restart)
    app.get(
        "/notebook/{notebook_id}/export.ipynb",
        response_class=JSONResponse,
        response_model=None,
    )(pages.export)

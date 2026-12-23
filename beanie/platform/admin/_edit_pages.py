"""
The pages that change data: delete one document or many, add one; and the one
write of a document changed in place (the save of the inline editor).

A delete or an add is a form, a review, then the change itself. The journal
entry is written before the change; if it cannot be written nothing is
changed. All writes go through the data service, so the mode, the database
privileges and the limits apply.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, cast
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from beanie._cells import describe
from beanie._codec.ids import id_text
from beanie._modes import Way
from beanie._odm.queries.scope import DELETED_KEY, row_is_marked
from beanie._rights import Right
from beanie.exceptions import (
    AccessError,
    BeanieError,
    FilterError,
    FormError,
    HookError,
    JournalError,
    PolicyError,
    StoredValueError,
    UnknownClassValueError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import (
    combine,
    parse_query,
    search_filter,
)
from beanie.platform.admin._common import (
    Render,
    capped,
    check_right,
    decode_doc_id,
    doc_path,
    fetch_document,
    link,
    opener,
)
from beanie.platform.admin._editing import (
    apply_nested_changes,
    document_json,
    fields_for_create,
    guard_filter,
    parse_create_form,
    read_json,
    split_model_problems,
    top_level_updates,
)
from beanie.platform.admin._models import Declared, declared_fields, id_types
from beanie.platform.admin._selection import picked_filter

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

SAMPLE_IDS = 10
DELETE_WORD = "delete"
SUMMARY_FIELDS = 5
# what a write of the panel can end with: the errors of Beanie (a refusal of
# the service, a hook that stopped a write by object, a stored value the model
# cannot read, a missing row), of the driver and the validation of the model
WRITE_ERRORS = (BeanieError, PyMongoError, ValidationError)


def is_htmx_fragment(request: Request) -> bool:
    """Whether the request asks for an HTMX partial rather than a full page."""
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Boosted") != "true"
    )


def htmx_trigger_response(
    triggers: dict[str, Any], *, status: int = 200
) -> HTMLResponse:
    """An empty HTMX response that skips swapping and dispatches client events."""
    return HTMLResponse(
        "",
        status_code=status,
        headers={
            "HX-Reswap": "none",
            "HX-Trigger": json.dumps(triggers),
        },
    )


def htmx_toast_error(status: int, message: str) -> HTMLResponse:
    """An HTMX danger toast response for inline actions that have no dialog."""
    return htmx_trigger_response(
        {"admin:toast": {"message": message, "tone": "danger"}},
        status=status,
    )


@dataclass(frozen=True)
class Deletable:
    """What a delete page works on: the service, the document, and whether
    the delete is permanent."""

    service: DataService
    document: dict[str, Any]
    hard: bool


class EditPages:
    """The handlers of these pages, one method each."""

    def __init__(self, state: AdminState, render: Render) -> None:
        self.state = state
        self.render = render
        self.open_collection = opener(state, render)

    async def _fresh_nav_counts(
        self, service: DataService, collection: str
    ) -> dict[str, str]:
        self.state.shell.invalidate_count(collection)
        return await self.state.shell.counts(service, [collection])

    @staticmethod
    def way(service: DataService, collection: str) -> Way:
        """How the panel deletes and restores: by object where the hooks
        must run, by query everywhere else (a document that does not fit the
        model can still be deleted and brought back)."""
        return Way.OBJECT if collection in service.run_hooks else Way.QUERY

    @staticmethod
    def flash(
        service: DataService, collection: str, action: str, way: Way
    ) -> list[tuple[str, str]]:
        """The notice after a write: which write, which way it went and
        whether the hooks ran."""
        if way is Way.QUERY:
            return [("flash", action)]
        hooks = collection in service.run_hooks
        return [("flash", f"{action}_hooks" if hooks else f"{action}_object")]

    async def write_edit(
        self,
        service: DataService,
        collection: str,
        document: dict[str, Any],
        values: dict[str, Any],
    ) -> None:
        """The one write of an edit of one document (the save in place): by
        object with the `$set` values. The old values of the fields are in
        the filter, so a change by someone else in between matches nothing."""
        await service.change(
            collection,
            guard_filter(document, values),
            top_level_updates(document, values),
            many=False,
            expected_count=1,
        )

    def limits(
        self, collection: str, names: Any
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The fields a model locks or leaves out of the editors: of the names
        in the document and of those the model declares."""
        view = self.state.models.view(collection)
        if view is None:
            return frozenset(), frozenset()
        return view.locked_and_omitted([*names, *view.declared])

    def declared(
        self, collection: str, document: Mapping[str, Any]
    ) -> dict[str, Declared]:
        """What the model declares of each field of a document."""
        return declared_fields(
            self.state.models.view(collection),
            document,
            id_types(self.state.models.views),
        )

    async def render_error(
        self,
        request: Request,
        *,
        status: int,
        heading: str,
        message: str,
        **extra: Any,
    ) -> HTMLResponse:
        """Render an error inside the dialog on HTMX requests, else error.html."""
        template = (
            "_dialog_error.html" if is_htmx_fragment(request) else "error.html"
        )
        return await self.render(
            request,
            template,
            status=status,
            heading=heading,
            message=message,
            **extra,
        )

    async def opened(
        self,
        request: Request,
        collection: str,
        right: Right,
        *,
        as_toast: bool = False,
    ) -> tuple[DataService | None, HTMLResponse | None]:
        """The service of a collection the person may open and may use for
        `right`, or the page that says why not."""
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return None, refusal
        refused = check_right(service, collection, right)
        if refused is not None:
            if as_toast and is_htmx_fragment(request):
                return None, htmx_toast_error(403, refused)
            return None, await self.forbid(request, refused)
        return service, None

    async def no_document(
        self, request: Request, collection: str, doc_id: str
    ) -> HTMLResponse:
        return await self.render_error(
            request,
            status=404,
            heading="There is no such document",
            message=f"{collection} has no document with the id {doc_id}.",
            back=link(request, f"/c/{quote(collection, safe='')}"),
            back_text=f"Back to {collection}",
        )

    async def forbid(self, request: Request, message: str) -> HTMLResponse:
        return await self.render_error(
            request,
            status=403,
            heading="This is not allowed here",
            message=message,
        )

    async def write_error(
        self,
        request: Request,
        problem: Exception,
        refused: str,
        failed: str | None = None,
    ) -> HTMLResponse:
        """
        The page for a write that did not happen. A log that cannot be
        written is a 503; a refusal by the policy says `refused`, any other
        failure of the service or the driver says `failed` (the same text
        when it is not given).
        """
        if isinstance(problem, JournalError):
            return await self.render_error(
                request,
                status=503,
                heading="Nothing was changed",
                message=describe_error(problem),
            )
        if isinstance(problem, StoredValueError):
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="The change was written, and the model refuses it",
                message=describe_error(problem),
            )
        policy = isinstance(problem, PolicyError | HookError)
        return await self.render_error(
            request,
            status=400,
            heading=refused if policy or failed is None else failed,
            message=describe_error(problem),
        )

    def model_problems(
        self,
        collection: str,
        document: dict[str, Any],
        changes: Any,
    ) -> list[str]:
        """What the model says about the document as it would be saved. The
        whole document is judged, because the object is built and saved whole
        (decision: a broken field nobody touched refuses the edit)."""
        view = self.state.models.view(collection)
        if view is None:
            return []
        return view.problems(apply_nested_changes(document, changes.set))

    def where(self, collection: str, doc_id: str | None = None) -> str:
        if doc_id is not None:
            return doc_path(collection, doc_id)
        return f"/c/{quote(collection, safe='')}"

    # ---------------------------------------------------------------- delete

    async def deleting(
        self,
        request: Request,
        collection: str,
        filter_: dict[str, Any],
        *,
        service: DataService,
        back: str,
        keep: list[tuple[str, str]],
        post_url: str,
        problems: list[str] | None = None,
        status: int = 200,
        hard: bool = False,
    ) -> HTMLResponse:
        problems = list(problems or [])
        soft_class = collection in service.soft_delete
        total = live = 0
        sample: list[Any] = []
        summary: list[tuple[str, str]] = []
        try:
            total = await service.count(
                collection, filter_, with_deleted=soft_class
            )
            live = (
                await service.count(collection, filter_)
                if soft_class
                else total
            )
            found = await service.find(
                collection,
                filter_,
                limit=capped(service, SAMPLE_IDS),
                with_deleted=soft_class,
            )
            sample = [describe(d.get("_id")).text for d in found.documents]
            if total == 1 and found.documents:
                summary = [
                    (str(key), describe(value).text)
                    for key, value in found.documents[0].items()
                    if not isinstance(value, dict | list | tuple)
                ][:SUMMARY_FIELDS]
        except (AccessError, PyMongoError) as problem:
            problems.append(describe_error(problem))
        # Only deleted documents match: there is nothing to mark, so the
        # window is the permanent one. Some live: the person chooses.
        forced = soft_class and live == 0 and total > 0
        hard = soft_class and (hard or forced)
        choice = soft_class and live > 0
        count = total if hard or not soft_class else live
        # the choice is a radio of the window; without one, the permanent
        # delete is a hidden field
        keep = [(k, v) for k, v in keep if k != "hard"]
        if hard and not choice:
            keep.append(("hard", "1"))
        refused = False
        if count > 0:
            try:
                # the cap, the plan of the filter and the hard delete rule
                # are the service's own: the dry run says what the real
                # delete would say
                await service.delete(
                    collection,
                    filter_,
                    many=True,
                    hard=hard,
                    dry_run=True,
                    way=self.way(service, collection),
                )
            except (AccessError, PyMongoError) as problem:
                refused = True
                problems.append(describe_error(problem))
        in_dialog = is_htmx_fragment(request)
        return await self.render(
            request,
            "_dialog_delete.html" if in_dialog else "delete.html",
            status=status,
            collection=collection,
            count=count,
            live=live,
            total=total,
            sample=sample,
            summary=summary,
            more=max(0, total - len(sample)),
            keep=keep,
            post_url=post_url,
            back=back,
            problems=problems,
            can_confirm=count > 0 and not refused,
            database=service.database.name,
            hard=hard,
            choice=choice,
            soft=soft_class and not hard,
            word=DELETE_WORD,
            in_dialog=in_dialog,
        )

    async def deletable(
        self,
        request: Request,
        collection: str,
        doc_id: str,
        hard: bool,
    ) -> Deletable | HTMLResponse:
        """
        The service, the document and whether the delete is permanent, or the
        page that says why not. A document of a soft delete class can be
        deleted permanently, and one that is marked already can only be.
        """
        service, refusal = await self.opened(request, collection, Right.DELETE)
        if service is None:
            return cast(HTMLResponse, refusal)
        soft_class = collection in service.soft_delete
        document = await fetch_document(
            service,
            collection,
            doc_id,
            with_deleted=soft_class,
            whole_strings=False,
        )
        if document is None:
            return await self.no_document(request, collection, doc_id)
        key = service.soft_delete.get(collection, DELETED_KEY)
        hard = soft_class and (hard or row_is_marked(document, key))
        return Deletable(service, document, hard)

    async def delete_one_page(
        self,
        request: Request,
        collection: str,
        doc_id: str,
        hard: bool = False,
    ) -> Any:
        doc_id = decode_doc_id(doc_id)
        found = await self.deletable(request, collection, doc_id, hard)
        if not isinstance(found, Deletable):
            return found
        service, document, hard = found.service, found.document, found.hard
        gone = row_is_marked(
            document, service.soft_delete.get(collection, DELETED_KEY)
        )
        keep = [("id", doc_id)] + ([("hard", "1")] if hard else [])
        return await self.deleting(
            request,
            collection,
            {"_id": document["_id"]},
            service=service,
            back=link(
                request,
                self.where(collection, doc_id),
                [("deleted", "1")] if gone else [],
            ),
            keep=keep,
            post_url=link(request, self.where(collection, doc_id) + "/delete"),
            hard=hard,
        )

    async def delete_one(
        self, request: Request, collection: str, doc_id: str
    ) -> Any:
        doc_id = decode_doc_id(doc_id)
        form = await request.form()
        wanted = str(form.get("hard") or "") == "1"
        found = await self.deletable(request, collection, doc_id, wanted)
        if not isinstance(found, Deletable):
            return found
        service, document, hard = found.service, found.document, found.hard
        flt = {"_id": document["_id"]}
        typed = str(form.get("confirm_word") or form.get("confirm") or "")
        if hard and typed.strip() != DELETE_WORD:
            gone = row_is_marked(
                document, service.soft_delete.get(collection, DELETED_KEY)
            )
            return await self.deleting(
                request,
                collection,
                flt,
                service=service,
                back=link(
                    request,
                    self.where(collection, doc_id),
                    [("deleted", "1")] if gone else [],
                ),
                keep=[("id", doc_id), ("hard", "1")],
                post_url=link(
                    request, self.where(collection, doc_id) + "/delete"
                ),
                problems=[
                    f"Type the word {DELETE_WORD} to confirm that the "
                    "document is deleted permanently."
                ],
                status=400,
                hard=True,
            )
        return await self.run_delete(
            request,
            service,
            collection,
            flt,
            1,
            hard=hard,
            doc_id=doc_id,
        )

    async def run_delete(
        self,
        request: Request,
        service: DataService,
        collection: str,
        filter_: dict[str, Any],
        count: int,
        hard: bool = False,
        *,
        doc_id: str | None = None,
        picked_ids: list[str] | None = None,
    ) -> Any:
        way = self.way(service, collection)
        try:
            await service.delete(
                collection,
                filter_,
                many=count != 1,
                expected_count=count,
                hard=hard,
                way=way,
            )
        except WRITE_ERRORS as problem:
            return await self.write_error(
                request, problem, "The deletion was refused"
            )
        self.state.shell.invalidate_count(collection)
        if is_htmx_fragment(request):
            soft_deleted = collection in service.soft_delete and not hard
            message = (
                "Document deleted."
                if count == 1
                else f"Deleted {count} documents."
            )
            toast: dict[str, Any] = {"message": message, "tone": "ok"}
            if soft_deleted and doc_id is not None:
                toast["undo_url"] = link(
                    request, self.where(collection, doc_id) + "/restore"
                )
                toast["undo_label"] = "Undo"
            current_url = request.headers.get("HX-Current-URL", "")
            if (
                doc_id is not None
                and urlparse(current_url).path.rstrip("/")
                == link(request, self.where(collection, doc_id)).rstrip("/")
            ):
                refresh: dict[str, Any] = (
                    {
                        "redirect_url": link(
                            request,
                            self.where(collection, doc_id),
                            [("deleted", "1")],
                        )
                    }
                    if soft_deleted
                    else {
                        "redirect_url": link(request, self.where(collection))
                    }
                )
            elif doc_id is not None:
                refresh = {"removed_ids": [doc_id], "clear_selection": True}
            elif picked_ids:
                refresh = {
                    "removed_ids": list(picked_ids),
                    "clear_selection": True,
                }
            else:
                refresh = {"reload_page": True, "clear_selection": True}
            refresh["nav_counts"] = await self._fresh_nav_counts(
                service, collection
            )
            return htmx_trigger_response(
                {
                    "admin:close-dialog": True,
                    "admin:toast": toast,
                    "admin:refresh-list": refresh,
                }
            )
        return RedirectResponse(
            link(
                request,
                self.where(collection),
                self.flash(service, collection, "deleted", way)
                + ([("deleted", "1")] if hard else []),
            ),
            status_code=303,
        )

    async def restore_one(
        self, request: Request, collection: str, doc_id: str
    ) -> Any:
        """Bring back a document a soft delete marked (the right to delete
        is the right to restore)."""
        doc_id = decode_doc_id(doc_id)
        htmx = is_htmx_fragment(request)
        service, refusal = await self.opened(
            request, collection, Right.DELETE, as_toast=htmx
        )
        if service is None:
            return refusal
        soft = collection in service.soft_delete
        document = await fetch_document(
            service,
            collection,
            doc_id,
            with_deleted=soft,
            whole_strings=False,
        )
        if document is None:
            if htmx:
                return htmx_toast_error(
                    404, f"{collection} has no document with the id {doc_id}."
                )
            return await self.no_document(request, collection, doc_id)
        if not soft or not row_is_marked(
            document, service.soft_delete[collection]
        ):
            if htmx:
                return htmx_toast_error(
                    400, "The document is not marked as deleted."
                )
            return await self.render(
                request,
                "error.html",
                status=400,
                heading="There is nothing to restore",
                message="The document is not marked as deleted.",
            )
        way = self.way(service, collection)
        try:
            await service.restore(
                collection,
                {"_id": document["_id"]},
                many=False,
                expected_count=1,
                way=way,
            )
        except WRITE_ERRORS as problem:
            if htmx:
                if isinstance(problem, JournalError):
                    return htmx_toast_error(
                        503,
                        f"Nothing was changed: {describe_error(problem)}",
                    )
                return htmx_toast_error(400, describe_error(problem))
            return await self.write_error(
                request, problem, "The restore was refused"
            )
        self.state.shell.invalidate_count(collection)
        if htmx:
            nav_counts = await self._fresh_nav_counts(service, collection)
            return htmx_trigger_response(
                {
                    "admin:toast": {
                        "message": "Document restored.",
                        "tone": "ok",
                    },
                    "admin:refresh-list": {
                        "reload_page": True,
                        "nav_counts": nav_counts,
                    },
                }
            )
        return RedirectResponse(
            link(
                request,
                self.where(collection, doc_id),
                self.flash(service, collection, "restored", way),
            ),
            status_code=303,
        )

    async def delete_many_page(
        self,
        request: Request,
        collection: str,
        f: Annotated[list[str] | None, Query()] = None,
        raw: str | None = None,
        q: str = "",
        ids: Annotated[list[str] | None, Query()] = None,
        hard: bool = False,
    ) -> Any:
        service, refusal = await self.opened(request, collection, Right.DELETE)
        if service is None:
            return refusal
        hard = hard and collection in service.soft_delete
        flt, error, keep = await self.many_filter(
            service, collection, f or [], raw, q, ids or [], hard
        )
        if error or not flt:
            return await self.render_error(
                request,
                status=400,
                heading="There is nothing to delete yet",
                message=error
                or "Add a filter first: this page deletes what a filter matches, never a whole collection.",
                back=link(request, self.where(collection)),
                back_text="Back to the collection",
            )
        return await self.deleting(
            request,
            collection,
            flt,
            service=service,
            back=link(request, self.where(collection), keep),
            keep=keep,
            post_url=link(request, self.where(collection) + "/delete"),
            hard=hard,
        )

    async def many_filter(
        self,
        service: DataService,
        collection: str,
        f: list[str],
        raw: str | None,
        q: str = "",
        ids: list[str] | None = None,
        hard: bool = False,
    ) -> tuple[dict[str, Any], str | None, list[tuple[str, str]]]:
        schema = service.declared(collection)
        flt, _, _, error = parse_query(
            schema.root, f, raw, None, id_types(self.state.models.views)
        )
        keep = [("f", text) for text in f]
        if raw:
            keep = [("raw", raw)]
        if ids and not error:
            try:
                flt = combine(flt, picked_filter(service, collection, ids))
            except (FilterError, AccessError, PyMongoError) as problem:
                error = describe_error(problem)
            keep += [("ids", text) for text in ids]
        view = self.state.models.view(collection)
        if view is not None and not error:
            searched = search_filter(view.search_fields, q)
            if q.strip():
                keep.append(("q", q))
            if flt or searched:
                flt = combine(searched, flt)
        if hard and not error:
            keep.append(("hard", "1"))
        return flt, error, keep

    @staticmethod
    def _previewed_count(
        form: Mapping[str, Any], *, hard: bool, count: int
    ) -> int | str:
        if hard and "expected_total" in form:
            raw = form.get("expected_total")
        elif not hard and "expected_live" in form:
            raw = form.get("expected_live")
        elif "expected_count" in form:
            raw = form.get("expected_count")
        else:
            raw = None
        if raw is None or not str(raw).strip():
            return "Preview the matching documents before confirming the deletion."
        try:
            previewed = int(str(raw).strip())
        except ValueError:
            previewed = -1
        if previewed < 0:
            return (
                "The expected document count is not valid. "
                "Review the list and confirm again."
            )
        if previewed != count:
            return (
                f"The matching count changed from {previewed} to {count}. "
                "Review the updated list and confirm again."
            )
        return previewed

    async def delete_many(self, request: Request, collection: str) -> Any:
        service, refusal = await self.opened(request, collection, Right.DELETE)
        if service is None:
            return refusal
        form = await request.form()
        f = [str(v) for v in form.getlist("f")]
        raw = str(form.get("raw") or "") or None
        q = str(form.get("q") or "")
        picked = [str(v) for v in form.getlist("ids")]
        hard = (
            str(form.get("hard") or "") == "1"
            and collection in service.soft_delete
        )
        flt, error, keep = await self.many_filter(
            service, collection, f, raw, q, picked, hard
        )
        if error or not flt:
            return await self.render_error(
                request,
                status=400,
                heading="There is nothing to delete",
                message=error or "A filter is needed.",
            )
        try:
            if collection in service.soft_delete:
                live = await service.count(collection, flt)
                total = await service.count(collection, flt, with_deleted=True)
                # only deleted documents match: the delete can only be
                # the permanent one (the window says so)
                hard = hard or (live == 0 and total > 0)
                count = total if hard else live
            else:
                count = await service.count(collection, flt)
            await service.delete(
                collection,
                flt,
                many=True,
                dry_run=True,
                hard=hard,
                way=self.way(service, collection),
            )
        except (AccessError, PyMongoError) as problem:
            return await self.render_error(
                request,
                status=400,
                heading="The deletion was refused",
                message=describe_error(problem),
            )
        previewed = self._previewed_count(form, hard=hard, count=count)
        if isinstance(previewed, str):
            return await self.deleting(
                request,
                collection,
                flt,
                service=service,
                back=link(request, self.where(collection), keep),
                keep=keep,
                post_url=link(request, self.where(collection) + "/delete"),
                problems=[previewed],
                status=400,
                hard=hard,
            )
        if hard:
            typed = str(
                form.get("confirm_word") or form.get("confirm") or ""
            ).strip()
            problem_text = (
                f"Type the word {DELETE_WORD} to confirm that the "
                "documents are deleted permanently."
            )
            confirmed = typed == DELETE_WORD
        else:
            typed = str(
                form.get("confirm_count") or form.get("confirm") or ""
            ).strip()
            problem_text = (
                f"Type the number {count} to confirm that this many "
                "documents are deleted."
            )
            confirmed = count <= 1 or typed == str(count)
        if not confirmed:
            return await self.deleting(
                request,
                collection,
                flt,
                service=service,
                back=link(request, self.where(collection), keep),
                keep=keep,
                post_url=link(request, self.where(collection) + "/delete"),
                problems=[problem_text],
                status=400,
                hard=hard,
            )
        return await self.run_delete(
            request,
            service,
            collection,
            flt,
            previewed,
            hard=hard,
            picked_ids=picked
            if picked and not f and not raw and not q.strip()
            else None,
        )

    # ------------------------------------------------------------------- new

    async def new_form(
        self,
        request: Request,
        collection: str,
        text: str,
        service: DataService,
        problems: list[str] | None = None,
        status: int = 200,
        warnings: list[str] | None = None,
        *,
        mode: str | None = None,
        values: Mapping[str, Any] | None = None,
        raw_form: Mapping[str, str] | None = None,
        field_errors: Mapping[str, str] | None = None,
        include_hidden: bool = False,
        copying: bool = False,
    ) -> HTMLResponse:
        view = self.state.models.view(collection)
        has_form = view is not None
        active_mode = (
            "json"
            if not has_form
            else (mode if mode in ("form", "json") else "form")
        )
        groups = (
            fields_for_create(
                view,
                id_types(self.state.models.views),
                values=values,
                raw_form=raw_form,
                field_errors=field_errors,
                include_hidden=include_hidden,
            )
            if view is not None
            else []
        )
        in_dialog = is_htmx_fragment(request)
        heading = (
            f"Duplicate document in {collection}"
            if copying
            else f"New document in {collection}"
        )
        return await self.render(
            request,
            "_dialog_create.html" if in_dialog else "new.html",
            status=status,
            in_dialog=in_dialog,
            heading=heading,
            collection=collection,
            text=text,
            mode=active_mode,
            has_form=has_form,
            groups=groups,
            include_hidden=include_hidden,
            save_url=link(request, self.where(collection) + "/new/save"),
            back=link(request, self.where(collection)),
            problems=problems or [],
            warnings=warnings or [],
            database=service.database.name,
        )

    async def new_page(
        self, request: Request, collection: str, copy: str | None = None
    ) -> Any:
        service, refusal = await self.opened(request, collection, Right.CREATE)
        if service is None:
            return refusal
        text = "{\n  \n}"
        warnings: list[str] = []
        kept: dict[str, Any] | None = None
        hidden: list[str] = []
        if copy is not None:
            try:
                source = await fetch_document(service, collection, copy)
            except (AccessError, PyMongoError) as problem:
                return await self.new_form(
                    request,
                    collection,
                    text,
                    service,
                    problems=[describe_error(problem)],
                    status=400,
                )
            if source is not None:
                view = self.state.models.view(collection)
                # a copy is a whole document: every field the model declares
                # goes in, whatever `fields` and `exclude` show
                kept = {
                    k: v
                    for k, v in source.items()
                    if k != "_id" and (view is None or k in view.declared)
                }
                text = document_json(kept)
                hidden = [
                    k for k in kept if view is not None and not view.shown(k)
                ]
                if hidden:
                    warnings.append(
                        f"The fields {', '.join(hidden)} are hidden in this "
                        "panel (fields or exclude), and they are included in "
                        "the copy."
                    )
        return await self.new_form(
            request,
            collection,
            text,
            service,
            warnings=warnings,
            values=kept,
            include_hidden=bool(hidden),
            copying=kept is not None,
        )

    def new_problems(
        self, collection: str, document: dict[str, Any]
    ) -> list[str]:
        """A new document must be one the model accepts."""
        view = self.state.models.view(collection)
        if view is None:
            return []
        try:
            view.model_of(document)
        except UnknownClassValueError:
            known = ", ".join(view.classes)
            return [
                f"{view.class_key}: the class id of the document is not a "
                f"class of '{collection}'. Use one of the class ids: "
                f"{known}; or leave '{view.class_key}' out to write the "
                "root class."
            ]
        extra = [
            f"{name}: the model has no such field"
            for name in view.undeclared(document)
        ]
        if extra:
            return extra
        return view.problems(document)

    def read_new(self, text: str) -> dict[str, Any]:
        document = read_json(text)
        if not isinstance(document, dict):
            raise FormError(
                "a document is a JSON object",
                hint='Write the document as a JSON object, for example {"name": "a"}.',
            )
        if any(str(key).startswith("$") for key in document):
            raise FormError(
                "a field name cannot start with $",
                hint="Rename the field so that it does not start with $.",
            )
        return document

    async def new_checked(
        self,
        request: Request,
        collection: str,
        text: str,
        service: DataService,
        *,
        raw_form: Mapping[str, str] | None = None,
        include_hidden: bool = False,
    ) -> tuple[dict[str, Any] | None, HTMLResponse | None]:
        """The new document in `text` when the model accepts it, else the
        drawer/form again with why not, preserving what was typed."""
        try:
            document = self.read_new(text)
        except ValueError as problem:
            return None, await self.new_form(
                request,
                collection,
                text,
                service,
                problems=[
                    f"The document cannot be read: {describe_error(problem)}"
                ],
                status=400,
                mode="json",
                raw_form=raw_form,
                include_hidden=include_hidden,
            )
        wrong = self.new_problems(collection, document)
        if wrong:
            return None, await self.new_form(
                request,
                collection,
                text,
                service,
                problems=wrong,
                status=400,
                mode="json",
                raw_form=raw_form,
                include_hidden=include_hidden,
            )
        return document, None

    async def new_refused(
        self,
        request: Request,
        collection: str,
        text: str,
        service: DataService,
        problem: Exception,
        *,
        mode: str = "json",
        raw_form: Mapping[str, str] | None = None,
        include_hidden: bool = False,
    ) -> HTMLResponse:
        """The drawer/form of a new document again, with what was typed and why
        the write did not add it (a log that cannot be written is a 503, any
        other refusal a 400)."""
        return await self.new_form(
            request,
            collection,
            text,
            service,
            problems=[describe_error(problem)],
            status=503 if isinstance(problem, JournalError) else 400,
            mode=mode,
            raw_form=raw_form,
            include_hidden=include_hidden,
        )

    async def new_save(self, request: Request, collection: str) -> Any:
        service, refusal = await self.opened(request, collection, Right.CREATE)
        if service is None:
            return refusal
        form_data = await request.form()
        raw_form = {k: str(v) for k, v in form_data.items()}
        include_hidden = raw_form.get("include_hidden") == "1" or any(
            k.startswith("f_")
            and (view := self.state.models.view(collection)) is not None
            and not view.shown(k[2:])
            for k in raw_form
        )
        raw_mode = raw_form.get("mode")
        if raw_mode is None:
            mode = "json"
        elif raw_mode in ("form", "json"):
            mode = raw_mode
        else:
            return await self.new_form(
                request,
                collection,
                raw_form.get("document", ""),
                service,
                problems=[
                    f"Unsupported create mode {raw_mode!r}: choose 'form' or 'json'."
                ],
                status=400,
                raw_form=raw_form,
                include_hidden=include_hidden,
            )

        view = self.state.models.view(collection)
        raw_json = raw_form.get("document", "")
        if mode == "form" and view is not None:
            ids = id_types(self.state.models.views)
            parsed = parse_create_form(
                view, ids, raw_form, include_hidden=include_hidden
            )
            field_names = {
                f.name
                for group in fields_for_create(
                    view, ids, include_hidden=include_hidden
                )
                for f in group.fields
            }
            if parsed.field_errors:
                return await self.new_form(
                    request,
                    collection,
                    raw_json,
                    service,
                    status=400,
                    mode="form",
                    raw_form=raw_form,
                    field_errors=parsed.field_errors,
                    include_hidden=include_hidden,
                )
            wrong = self.new_problems(collection, parsed.document)
            if wrong:
                f_errors, top = split_model_problems(wrong, field_names)
                return await self.new_form(
                    request,
                    collection,
                    raw_json,
                    service,
                    problems=top,
                    status=400,
                    mode="form",
                    raw_form=raw_form,
                    field_errors=f_errors,
                    include_hidden=include_hidden,
                )
            document = parsed.document
        else:
            document_or_none, again = await self.new_checked(
                request,
                collection,
                raw_json,
                service,
                raw_form=raw_form,
                include_hidden=include_hidden,
            )
            if document_or_none is None:
                return again
            document = document_or_none

        try:
            added = await service.insert(collection, [document])
        except WRITE_ERRORS as problem:
            shown = (
                raw_json if mode == "json" else document_json(document)
            )
            return await self.new_refused(
                request,
                collection,
                shown,
                service,
                problem,
                mode=mode,
                raw_form=raw_form,
                include_hidden=include_hidden,
            )

        self.state.shell.invalidate_count(collection)
        doc_url = link(request, self.where(collection, id_text(added.ids[0])))
        if is_htmx_fragment(request):
            nav_counts = await self._fresh_nav_counts(service, collection)
            return htmx_trigger_response(
                {
                    "admin:close-dialog": True,
                    "admin:toast": {
                        "message": "Document created.",
                        "tone": "ok",
                    },
                    "admin:refresh-list": {
                        "redirect_url": doc_url,
                        "nav_counts": nav_counts,
                    },
                }
            )
        return RedirectResponse(
            link(
                request,
                self.where(collection, id_text(added.ids[0])),
                self.flash(service, collection, "added", Way.OBJECT),
            ),
            status_code=303,
        )


def add_edit_routes(app: FastAPI, state: AdminState, render: Render) -> None:
    pages = EditPages(state, render)
    app.get(
        "/c/{collection}/d/{doc_id}/delete",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.delete_one_page)
    app.post(
        "/c/{collection}/d/{doc_id}/delete",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.delete_one)
    app.post(
        "/c/{collection}/d/{doc_id}/restore",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.restore_one)
    app.get(
        "/c/{collection}/delete",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.delete_many_page)
    app.post(
        "/c/{collection}/delete",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.delete_many)
    app.get(
        "/c/{collection}/new",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.new_page)
    app.post(
        "/c/{collection}/new/save",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.new_save)

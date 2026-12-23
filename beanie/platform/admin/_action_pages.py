"""
The "with the selected" actions of a model.

A `ModelAdmin` lists functions in `actions`. A person ticks documents in the
table, picks an action and confirms it on a page that says how many documents
it will run on. The function gets an `ActionContext` and may return a short
text that is shown when it is done.

The panel decides which documents the action sees: only those that exist and
that the role may change. The
action runs only where changes are allowed at all (the mode and the database
user), is written to the edit log first, and sees at most `MAX_SELECTED`
documents at a time.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from beanie._cells import describe
from beanie._codec.ids import id_adapter, id_text
from beanie._odm.utils.stored_walk import convert_stored
from beanie._rights import Right
from beanie.documents import Document
from beanie.exceptions import (
    AccessError,
    FilterError,
    InvalidIdError,
    JournalError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._audited import audited
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import coerce
from beanie.platform.admin._common import (
    Render,
    capped,
    check_right,
    link,
    opener,
    who,
)
from beanie.platform.admin._edit_pages import (
    htmx_trigger_response,
    is_htmx_fragment,
)
from beanie.platform.admin._models import ModelView
from beanie.platform.introspection._ir import FieldSchema

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

log = logging.getLogger("beanie.platform.admin")

MAX_SELECTED = 100
SAMPLE = 10


@dataclass(frozen=True)
class ActionContext:
    """
    What an action is given.

    - `ids`: the ids of the selected documents, in the type the model
      declares for `id` (a `UUID`, an `ObjectId`, an `int`, a `Decimal` or
      a type of your own).
    - `model`: the Beanie document class.
    - `service`: a guarded data service (the person's mode, limits and
      rights apply). Use it for changes that should be held to those rules.
    - `request`: the web request, for who is asking.
    - `user`: the name of the person, or None in the local mode.
    """

    request: Any
    model: type[Document]
    collection: str
    ids: list[Any]
    service: DataService
    user: str | None


def hydrate_ids(model: type[Document], stored: list[Any]) -> list[Any]:
    """The stored ids as the model's declared id type reads them (a UUID
    stored as binary comes back a `UUID`, a `Decimal128` a `Decimal`).
    `InvalidIdError` for a stored id that type refuses; the `ValidationError`
    of pydantic is its cause."""
    adapter = id_adapter(model)
    hydrated: list[Any] = []
    for value in stored:
        try:
            hydrated.append(
                adapter.validate_python(
                    convert_stored(model, {"_id": value})["_id"]
                )
            )
        except ValidationError as error:
            name = model.__name__
            raise InvalidIdError(
                f"{value!r} is not a valid {name} id",
                hint=f"The id must fit the type {name} declares for `id`: "
                f"{error.errors()[0]['msg']}.",
            ) from error
    return hydrated


@dataclass(frozen=True)
class Selection:
    """What an action page works on: the service, the model, the chosen
    action and the documents it will see."""

    service: DataService
    view: ModelView
    chosen: Any
    ids: list[Any]


def reported_count(outcome: Any) -> int | None:
    """How many documents the action says it changed (an `affected` number on
    what it returns, as the result of a service call has), or None: the page
    does not make a number up."""
    value = getattr(outcome, "affected", None)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def finished_text(outcome: Any, selected: int) -> str:
    count = reported_count(outcome)
    if count is not None:
        return f"Done on {count} documents."
    return f"Ran on {selected} selected documents."


def journal_answer(ran: bool, why: str) -> tuple[int, str, str]:
    """The answer for a JournalError, by how far the action got: the entry did
    not open (nothing ran), or the action itself raised it after it started
    (some documents may have changed)."""
    if ran:
        return (
            500,
            "The action failed",
            f"The action stopped with an error of the edit log, and some "
            f"documents may have changed: {why}",
        )
    return 503, "Nothing was changed", why


def action_name(action: Any) -> str:
    return str(action.__name__)


def action_label(action: Any) -> str:
    """The first line of the docstring, else the name made readable."""
    text = inspect.getdoc(action)
    if text:
        return text.strip().splitlines()[0].rstrip(".")
    return action_name(action).replace("_", " ").capitalize()


def action_failure_text(problem: Exception) -> str:
    """What is kept and shown when an action of the host raised."""
    if isinstance(problem, AccessError | PyMongoError):
        return describe_error(problem)
    return f"the action failed: {type(problem).__name__}"


class ActionPages:
    """The handlers of these pages, one method each."""

    def __init__(self, state: AdminState, render: Render) -> None:
        self.state = state
        self.render = render
        self.open_collection = opener(state, render)

    def where(self, collection: str) -> str:
        return f"/c/{quote(collection, safe='')}"

    async def refuse(
        self, request: Request, status: int, heading: str, text: str
    ) -> HTMLResponse:
        template = (
            "_dialog_error.html" if is_htmx_fragment(request) else "error.html"
        )
        return await self.render(
            request, template, status=status, heading=heading, message=text
        )

    async def prepared(
        self, request: Request, collection: str
    ) -> Selection | HTMLResponse:
        """
        The service, the model, the chosen action and the documents it will
        see, or the page that says why not.
        """
        service, refusal = await self.open_collection(request, collection)
        if service is None:
            return cast(HTMLResponse, refusal)
        view = self.state.models.view(collection)
        if view is None or not view.actions:
            return await self.refuse(
                request,
                404,
                "There are no actions here",
                f"{collection} has no actions.",
            )
        refused = check_right(service, collection, Right.EDIT)
        if refused is not None:
            return await self.refuse(
                request,
                403,
                "This is not allowed here",
                refused,
            )
        form = await request.form()
        wanted = str(form.get("action", ""))
        chosen = next(
            (a for a in view.actions if action_name(a) == wanted), None
        )
        if chosen is None:
            return await self.refuse(
                request,
                400,
                "No such action",
                f"There is no action {wanted!r}.",
            )
        texts = [str(v) for v in form.getlist("id")]
        if not texts:
            return await self.refuse(
                request,
                400,
                "Nothing is selected",
                "Tick at least one document first.",
            )
        most = capped(service, MAX_SELECTED)
        if len(texts) > most:
            return await self.refuse(
                request,
                400,
                "Too many documents",
                f"An action runs on at most {most} documents at a time.",
            )
        try:
            kind = FieldSchema("_id", service.id_type(collection))
            wanted_ids = [
                coerce(text, kind, document_id=True) for text in texts
            ]
            found = await service.find(
                collection,
                {"_id": {"$in": wanted_ids}},
                limit=most,
            )
        except (FilterError, AccessError, PyMongoError) as problem:
            return await self.refuse(
                request,
                400,
                "The selection cannot be used",
                describe_error(problem),
            )
        ids = [document["_id"] for document in found.documents]
        if not ids:
            return await self.refuse(
                request,
                404,
                "Nothing to run on",
                "None of the selected documents can be found.",
            )
        return Selection(service, view, chosen, ids)

    async def confirm(self, request: Request, collection: str) -> Any:
        selection = await self.prepared(request, collection)
        if not isinstance(selection, Selection):
            return selection
        service, chosen, ids = (
            selection.service,
            selection.chosen,
            selection.ids,
        )
        in_dialog = is_htmx_fragment(request)
        return await self.render(
            request,
            "_dialog_action.html" if in_dialog else "action.html",
            collection=collection,
            label=action_label(chosen),
            action_id=action_name(chosen),
            count=len(ids),
            sample=[describe(i).text for i in ids[:SAMPLE]],
            more=max(0, len(ids) - SAMPLE),
            ids=[id_text(i) for i in ids],
            run_url=link(request, self.where(collection) + "/action/run"),
            back=link(request, self.where(collection)),
            done=None,
            database=service.database.name,
            in_dialog=in_dialog,
        )

    async def run(self, request: Request, collection: str) -> Any:
        selection = await self.prepared(request, collection)
        if not isinstance(selection, Selection):
            return selection
        service, view, chosen, ids = (
            selection.service,
            selection.view,
            selection.chosen,
            selection.ids,
        )
        name = action_name(chosen)
        try:
            typed_ids = hydrate_ids(view.model, ids)
        except InvalidIdError as problem:
            return await self.refuse(
                request,
                400,
                "The selection cannot be used",
                describe_error(problem),
            )
        context = ActionContext(
            request=request,
            model=view.model,
            collection=collection,
            ids=typed_ids,
            service=service,
            user=who(request),
        )

        ran = False

        async def perform() -> Any:
            nonlocal ran
            ran = True
            if inspect.iscoroutinefunction(chosen):
                return await chosen(context)
            # a plain function may block: not on the loop of the panel
            outcome = await asyncio.to_thread(chosen, context)
            # a plain def that wraps an async function hands back its coroutine
            if inspect.isawaitable(outcome):
                outcome = await outcome
            return outcome

        try:
            outcome = await audited(
                self.state.journal,
                user=who(request),
                action=f"action:{name}",
                collection=collection,
                doc_ids=ids,
                detail={"action": name, "count": len(ids)},
                write=perform,
                affected=reported_count,
                # the action is the host's own code; whatever it raised, the
                # entry is closed as failed and the page says so, no crash
                catch=(Exception,),
                describe=action_failure_text,
            )
        except JournalError as problem:
            return await self.refuse(
                request, *journal_answer(ran, describe_error(problem))
            )
        except Exception as problem:
            log.exception("the action failed")
            return await self.refuse(
                request, 500, "The action failed", action_failure_text(problem)
            )
        # a text is the message; any other object (the result of a service
        # call) is not shown, only its count
        note = outcome[:500] if isinstance(outcome, str) and outcome else None
        done_text = note or finished_text(outcome, len(ids))
        if is_htmx_fragment(request):
            return htmx_trigger_response(
                {
                    "admin:close-dialog": True,
                    "admin:toast": {"message": done_text, "tone": "ok"},
                    "admin:refresh-list": {
                        "clear_selection": True,
                        "reload_page": True,
                    },
                }
            )
        return await self.render(
            request,
            "action.html",
            collection=collection,
            label=action_label(chosen),
            action_id=name,
            count=len(ids),
            sample=[],
            more=0,
            ids=[],
            run_url="",
            back=link(request, self.where(collection)),
            done=done_text,
            database=service.database.name,
        )


def add_action_routes(app: FastAPI, state: AdminState, render: Render) -> None:
    pages = ActionPages(state, render)
    app.post(
        "/c/{collection}/action",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.confirm)
    app.post(
        "/c/{collection}/action/run",
        response_class=HTMLResponse,
        response_model=None,
    )(pages.run)

"""
The one guard of the panel for everything that names a collection.

It is a dependency of the whole application, so a route with `{collection}`
in its path cannot be added without it: before the handler runs, the person
must be allowed to open that collection (the database is there, the
collection exists, and the role may reach it). The handler then works with
the service the guard opened.

A test lists the routes of the panel and fails for one that is not behind
the guard and not named as an exception with its reason.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, cast

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.routing import APIRoute
from pymongo.errors import PyMongoError

from beanie.exceptions import AccessError, DatabaseRefusedError, ExternalError
from beanie.exceptions._admin import (
    AssistantError,
    FilterError,
    PanelRefusalError,
)
from beanie.platform.access import describe_error
from beanie.platform.admin._common import (
    INLINE_ROUTE,
    OPENED,
    Refusal,
    check_collection,
)
from beanie.platform.admin._edit_pages import (
    htmx_toast_error,
    is_htmx_fragment,
)

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

Render = Callable[..., Awaitable[HTMLResponse]]


def collection_guard(
    state: AdminState, render: Render
) -> Callable[[Request], Awaitable[None]]:
    """The dependency of the application. See the module text."""

    async def guard(request: Request) -> None:
        collection = request.path_params.get("collection")
        if collection is None:
            return
        service, refusal = await check_collection(state, request, collection)
        if refusal is not None:
            raise PanelRefusalError(await _answer(request, render, refusal))
        request.scope[OPENED] = (collection, service)

    return guard


async def _answer(
    request: Request, render: Render, refusal: Refusal
) -> Response:
    """A page for a person at a browser, JSON for the API and the save in
    place (`/inline`, which a script sends), and for the
    expander of a reference (a fragment put under a link) the fragment that
    says it cannot be shown, as that place always did."""
    if request.url.path.endswith("/peek"):
        return await render(
            request, "peek.html", fragment=True, problem="cannot be shown"
        )
    path = request.url.path.removeprefix(request.scope.get("root_path", ""))
    route = request.scope.get("route")
    inline = isinstance(route, APIRoute) and route.path == INLINE_ROUTE
    if path.startswith("/api/") or inline:
        return JSONResponse(
            {"error": f"{refusal.heading}: {refusal.message}"},
            status_code=refusal.status,
        )
    if is_htmx_fragment(request):
        if path.endswith("/restore"):
            return htmx_toast_error(
                refusal.status, f"{refusal.heading}: {refusal.message}"
            )
        if request.headers.get(
            "HX-Target"
        ) == "admin-dialog-body" or path.endswith(
            ("/delete", "/action", "/action/run", "/new", "/new/save")
        ):
            return await render(
                request,
                "_dialog_error.html",
                status=refusal.status,
                heading=refusal.heading,
                message=refusal.message,
            )
    return await render(
        request,
        "error.html",
        status=refusal.status,
        heading=refusal.heading,
        message=refusal.message,
    )


def refusal_handler(request: Request, error: Exception) -> Response:
    """The answer for a raised PanelRefusalError (the only error registered)."""
    return cast(PanelRefusalError, error).response


def error_handler(
    render: Render,
) -> Callable[[Request, Exception], Awaitable[Response]]:
    """
    The answer for an error of the database, of the access rules or of a
    filter that a page did not name: the same page, fragment or JSON as a
    refusal of the guard, with the safe words of the error. A page that wants
    to show its own form with the error still catches it first.
    """

    async def answer(request: Request, error: Exception) -> Response:
        if isinstance(
            error, PyMongoError | ExternalError | DatabaseRefusedError
        ):
            refusal = Refusal(
                503, "The database cannot be reached", describe_error(error)
            )
        else:
            refusal = Refusal(
                400, "This cannot be done", describe_error(error)
            )
        return await _answer(request, render, refusal)

    return answer


def _validation_message(error: RequestValidationError) -> str:
    """Safe summary naming invalid parameters without echoing untrusted values."""
    names = list(
        dict.fromkeys(
            str(loc[-1])
            for item in error.errors()
            if (loc := item.get("loc"))
        )
    )
    if names:
        return f"Invalid value for parameter: {', '.join(names)}."
    return "One or more request parameters are invalid."


def validation_error_handler(
    render: Render,
) -> Callable[[Request, Exception], Awaitable[Response]]:
    """
    The answer for FastAPI request validation errors (invalid query, path, or
    form parameters): never return FastAPI's raw 422 JSON echoing untrusted
    input. Reuses `_answer` so browsers get escaped `error.html`, HTMX dialogs
    get `_dialog_error.html`, and `/api/` or inline endpoints get safe JSON.
    """

    async def answer(request: Request, error: Exception) -> Response:
        message = _validation_message(cast(RequestValidationError, error))
        refusal = Refusal(422, "Invalid request", message)
        return await _answer(request, render, refusal)

    return answer


ERRORS = (
    AccessError,
    PyMongoError,
    ExternalError,
    FilterError,
    AssistantError,
)

"""
The assistant that is off: the routes it would have, and the one answer for
them (403 with the reason). `AssistantPages` registers the
same list of routes when the assistant is on, so there is one list and the
panel answers the same paths in both cases.
"""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from beanie._modes import RunMode

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

# (method, path, name of the handler of `AssistantPages`)
ASSISTANT_ROUTES: tuple[tuple[str, str, str], ...] = (
    ("get", "/assistant/panel", "show"),
    ("get", "/assistant/context", "context"),
    ("post", "/assistant/ask", "ask"),
    ("post", "/assistant/decide", "decide"),
    ("post", "/assistant/mode", "pick_mode"),
    ("post", "/assistant/new", "new"),
    ("post", "/assistant/drop", "drop"),
    ("post", "/assistant/clear", "clear"),
)


def off_notice(reason: str | None) -> HTMLResponse:
    """The fragment of the chat that says why the assistant is off: 403."""
    return HTMLResponse(
        '<p class="notice notice-warn" role="status">'
        + escape(reason or "The assistant is off.")
        + "</p>",
        status_code=403,
    )


def add_assistant_off_routes(
    app: FastAPI, state: AdminState, render: Any, run: RunMode
) -> None:
    """The routes of an assistant whose package is not installed: each says
    why (`state.assistant_off`) with 403."""

    def off(request: Request) -> HTMLResponse:
        return off_notice(state.assistant_off)

    for method, path, _ in ASSISTANT_ROUTES:
        getattr(app, method)(
            path, response_class=HTMLResponse, response_model=None
        )(off)

"""
A feature that is off: one function per feature says why it
is off for this person, or None. The menu and the routes both call it, so a
link is shown exactly when the page answers, and every refusal is 403 with the
reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import HTMLResponse

from beanie._modes import NotebookMode, RunMode
from beanie._rights import Right
from beanie.platform.admin._common import Render, tool_refusal

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

ASSISTANT_HEADING = "The assistant is off"
ASSISTANT_NOT_YOURS = tool_refusal(Right.ASSISTANT)
NOTEBOOK_HEADING = "The notebook is off"
NOTEBOOK_NOT_YOURS_HEADING = "The notebook is not open to you"

EXPLAIN_ASSISTANT = {
    RunMode.LOCAL: "It was turned off in the config file (assistant = false in [admin]).",
    RunMode.SERVER: "An operator turns it on with assistant = true in the config "
    "file of the panel.",
    RunMode.EMBEDDED: "The site that hosts this panel turns it on.",
}
EXPLAIN_NOTEBOOK_CONTAINER = (
    'An operator of this panel turns it on with notebook = "container" in '
    "the [admin] section of the config file, and starts the notebook runner."
)
EXPLAIN_NOTEBOOK = {
    RunMode.LOCAL: 'It was turned off in the config file (notebook = "off" in [admin]).',
    RunMode.SERVER: EXPLAIN_NOTEBOOK_CONTAINER,
    RunMode.EMBEDDED: (
        'The site that hosts this panel turns it on with notebook = "container" '
        "and starts the notebook runner."
    ),
}


@dataclass(frozen=True)
class Off:
    """Why a feature is off for this person: the heading and the reason of
    the page (it answers 403)."""

    heading: str
    reason: str


async def feature_off(
    render: Render, request: Request, off: Off
) -> HTMLResponse:
    """The page of a feature that is off."""
    return await render(
        request,
        "error.html",
        status=403,
        heading=off.heading,
        message=off.reason,
    )


def assistant_off(
    state: AdminState, run: RunMode, principal: Any
) -> Off | None:
    """Why the assistant is off for this person, or None."""
    if state.assistant_off is not None:
        return Off(ASSISTANT_HEADING, state.assistant_off)
    # nobody signed in is only the local run: it has no people
    holds = (
        run is RunMode.LOCAL
        if principal is None
        else principal.holds(Right.ASSISTANT)
    )
    if not holds:
        return Off(ASSISTANT_HEADING, ASSISTANT_NOT_YOURS)
    return None


def notebook_off(
    state: AdminState, run: RunMode, principal: Any
) -> Off | None:
    """Why the notebook is off for this person, or None."""
    if state.notebook_off is not None:
        return Off(NOTEBOOK_HEADING, state.notebook_off)
    if (
        state.notebook_mode is NotebookMode.CONTAINER
        and run is not RunMode.LOCAL
        and not (principal is not None and principal.holds(Right.NOTEBOOK))
    ):
        return Off(
            NOTEBOOK_NOT_YOURS_HEADING,
            "Your role does not hold the right to the notebook with direct "
            "database access. Somebody who holds it can give it; an "
            "administrator does not hold it by being one.",
        )
    return None

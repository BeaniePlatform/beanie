"""Who asks, in the panel: the `Principal` of a request."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from beanie._modes import RunMode
from beanie.exceptions import AccessError, AdminSettingsError
from beanie.platform.access._principal import Principal
from beanie.platform.admin._security import SCOPE_PRINCIPAL


def principal_of(request: Any) -> Principal:
    """
    The person behind a request of the panel, the same object that the MCP
    has for the same person. A request with no principal is an error, never
    the owner: the owner is the person who started the local mode, and only
    there.
    """
    found = request.scope.get(SCOPE_PRINCIPAL)
    if not isinstance(found, Principal):
        raise AccessError(
            "this request carries no principal",
            hint="The guard of the panel sets it on every page that is not open.",
        )
    app = request.scope.get("app")
    run = getattr(getattr(app, "state", None), "run", None)
    if found.local and run not in (None, RunMode.LOCAL):
        raise AccessError(
            "the local owner principal is allowed only in the local mode",
            hint="Log in, or run the panel in the local mode.",
        )
    state = getattr(getattr(app, "state", None), "admin", None)
    if state is not None and not found.non_sensitive:
        index = state.non_sensitive()
        if index:
            return found.model_copy(update={"non_sensitive": index})
    return found


def listed_roles(authorizer: Any) -> Mapping[str, Any]:
    """The roles an authorizer lists (a `roles` mapping of name to role).
    One that lists none is refused, once, with a hint: the panel never guesses
    roles from the shape of an object."""
    held = getattr(authorizer, "roles", None)
    if not isinstance(held, Mapping):
        raise AdminSettingsError(
            f"the authorizer of this Auth ({type(authorizer).__name__}) "
            "does not list its roles, so the panel cannot tell what a person "
            "may do",
            hint="Write your own resolver that returns a Principal for each "
            "request, and give it to create_admin_app(auth=...), or give the "
            "authorizer a `roles` mapping of name to role.",
        )
    return held

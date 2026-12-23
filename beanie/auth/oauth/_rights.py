"""Who may link or unlink a provider account of a user."""

from __future__ import annotations

from typing import Any

from beanie.auth._result import AuthResult
from beanie.auth._right_names import Authority
from beanie.auth._tokens import SESSION


async def may_manage_links(auth: Any, principal: AuthResult[Any]) -> bool:
    """
    A person in a browser session may. A token may only when its user has the
    named right `Authority.LINK_ACCOUNTS` and the scopes of the token allow it: a narrow
    API token must not be able to take a sign-in method from its owner.
    """
    if principal.method == SESSION:
        return True
    return bool(await auth.acan(principal, Authority.LINK_ACCOUNTS))

"""What the login with a provider shares between the web adapters."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode

from beanie.auth._tokens import SESSION

if TYPE_CHECKING:
    from beanie.auth._result import AuthResult
    from beanie.auth.oauth._service import OAuthService

log = logging.getLogger("beanie.auth.oauth")

MAX_BODY = 32_768  # bytes of a back-channel logout request
INVALID_REQUEST = {"error": "invalid_request"}  # RFC 6749 section 5.2


def failure_location(error_url: str, code: str) -> str:
    """The error page with `?error=CODE`, and nothing else from the provider."""
    joiner = "&" if "?" in error_url else "?"
    return f"{error_url}{joiner}{urlencode({'error': code})}"


def link_conflict_uses_json(
    bearer_policy: bool, principal: AuthResult[Any] | None
) -> bool:
    """Return JSON for a non-session flow or an authenticated API caller."""
    return bearer_policy or (
        principal is not None and principal.method != SESSION
    )


async def backchannel_answer(
    service: OAuthService, name: str, body: bytes
) -> tuple[int, dict[str, str]]:
    """
    The answer to `POST .../backchannel-logout`: the status and the JSON body
    (Back-Channel Logout 1.0 section 2.8: 200 when the session ended or there
    was none, 400 when the request is not acceptable). Raises
    `UnknownProviderError` for a provider that has no such logout.
    """
    from beanie.exceptions import OAuthError

    if len(body) > MAX_BODY:
        return 400, INVALID_REQUEST
    try:
        found = parse_qs(
            body.decode("ascii"),
            keep_blank_values=True,
            strict_parsing=bool(body),
        ).get("logout_token", [])
    except ValueError:
        return 400, INVALID_REQUEST
    if len(found) != 1 or not found[0]:
        return 400, INVALID_REQUEST
    try:
        await service.backchannel_logout(name, found[0])
    except OAuthError as error:
        log.warning("back-channel logout from %s refused: %s", name, error)
        return 400, INVALID_REQUEST
    return 200, {}

"""The web adapters' shared token answers, cookies and request checks."""

from __future__ import annotations

import math
from collections.abc import MutableMapping, Sequence
from collections.abc import Set as AbstractSet
from enum import Enum
from typing import TYPE_CHECKING, Any

from beanie._time import as_utc
from beanie.auth._backends import Backend, RequestInfo, www_authenticate
from beanie.auth._browser import BrowserSettings
from beanie.auth._core._base import AuthBase, auth_now
from beanie.auth._result import AuthResult, Identified, IdentifyReason
from beanie.auth._same_origin import accepted_origin, same_origin
from beanie.auth._tokens import Issued, Session
from beanie.auth.csrf import SAFE_METHODS, _csrf_ok, csrf_token
from beanie.exceptions import (
    AuthRefusedError,
    AuthServiceUnavailableError,
    TooManyAttemptsError,
    UnauthenticatedError,
)

if TYPE_CHECKING:
    from starlette.responses import Response

NO_CACHE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
MAX_NEXT = 2048
STALE_COOKIES_SCOPE_KEY = "beanie.auth.stale_cookies"


def stale_cookie_of(identified: Identified[Any]) -> str | None:
    """Return the cookie name when `identify` refused a stale or junk cookie."""
    if (
        identified.reason in (IdentifyReason.INVALID, IdentifyReason.EXPIRED)
        and identified.credential is not None
        and identified.credential.cookie is not None
    ):
        return identified.credential.cookie
    return None


def record_stale_cookie(
    scope: MutableMapping[str, Any],
    *,
    cookie_name: str,
    settings: BrowserSettings,
) -> None:
    """Flag a stale session cookie on the ASGI scope for response cleanup."""
    entries: list[tuple[str, BrowserSettings]] = scope.setdefault(
        STALE_COOKIES_SCOPE_KEY, []
    )
    entries.append((cookie_name, settings))


def refusal_of(
    identified: Identified[Any], backends: Sequence[Backend]
) -> AuthRefusedError | AuthServiceUnavailableError | None:
    """
    The one place that maps what `identify` found to the error of the answer,
    for every adapter: a limit is `TooManyAttemptsError` (429 with
    `Retry-After`), a key provider that does not answer is
    `AuthServiceUnavailableError` (503), any other refused non-cookie
    credential is `UnauthenticatedError` (401 with the challenge,
    `invalid_token` for a bearer that was sent). Nobody, a stale or junk
    session cookie, and a found person give `None`.
    """
    reason = identified.reason
    if (
        reason is None
        or reason is IdentifyReason.NONE
        or stale_cookie_of(identified) is not None
    ):
        return None
    if reason is IdentifyReason.THROTTLED:
        return TooManyAttemptsError(identified.retry_after or 1.0)
    if reason is IdentifyReason.UNAVAILABLE:
        return AuthServiceUnavailableError(
            "the service that checks keys is down",
            retry_after=identified.retry_after,
            hint="Wait and try again when the identity provider is reachable.",
        )
    return UnauthenticatedError(www_authenticate(identified, backends))


def safe_next(value: str | None, root: str = "") -> str:
    """Where to go after a login: a path of our own, never another site. A
    value that is not such a path (another site, `//x`, a backslash, a control
    character, more than `MAX_NEXT` characters) gives the home path. `root` is
    put in front of the result, for an application mounted under a prefix."""
    if not value or len(value) > MAX_NEXT:
        return f"{root}/"
    if not value.startswith("/") or value.startswith("//"):
        return f"{root}/"
    if "\\" in value or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ):
        return f"{root}/"
    return root + value


class BrowserRejection(Enum):
    CSRF_TOKEN = (
        "the CSRF token is missing or wrong",
        "Send the token from the CSRF cookie in the configured CSRF header.",
    )
    ORIGIN = (
        "this request does not come from your own page",
        "Send the request from your application's own origin.",
    )
    COOKIE_WEBSOCKET_ORIGIN = (
        "this WebSocket requires an accepted origin",
        "Send one Origin matching the app or allowed_origins.",
    )


def check_ambient_browser_request(
    settings: BrowserSettings,
    backends: Sequence[Backend],
    info: RequestInfo,
    *,
    scheme: str,
    method: str | None,
) -> BrowserRejection | None:
    """Check same-origin before identify() when an ambient backend finds a credential."""
    if not settings.same_origin:
        return None
    if method is not None and method.upper() in SAFE_METHODS:
        return None
    if not any(
        backend.is_ambient and backend.transport.extract(info) is not None
        for backend in backends
    ):
        return None
    if not same_origin(
        {name.lower(): value for name, value in info.headers.items()},
        scheme=scheme,
        host=info.header("host") or "",
        allowed=settings.allowed_origins,
    ):
        return BrowserRejection.ORIGIN
    return None


def check_browser_request(
    settings: BrowserSettings,
    principal: AuthResult[Any],
    info: RequestInfo,
    *,
    scheme: str,
    method: str | None,
    websocket_origins: Sequence[str] = (),
) -> BrowserRejection | None:
    """Check an HTTP method, or a WebSocket upgrade when method is None."""
    if method is not None and method.upper() in SAFE_METHODS:
        return None
    cookie = principal.cookie
    if (
        method is not None
        and settings.csrf
        and cookie is not None
        and not _csrf_ok(
            info.cookies.get(cookie, ""),
            info.header(settings.csrf_header_name),
        )
    ):
        return BrowserRejection.CSRF_TOKEN
    if not settings.same_origin:
        return None
    host = info.header("host") or ""
    if method is None and cookie is not None:
        if not accepted_origin(
            websocket_origins,
            scheme=scheme,
            host=host,
            allowed=settings.allowed_origins,
        ):
            return BrowserRejection.COOKIE_WEBSOCKET_ORIGIN
    elif principal.ambient and not same_origin(
        {name.lower(): value for name, value in info.headers.items()},
        scheme=scheme,
        host=host,
        allowed=settings.allowed_origins,
    ):
        return BrowserRejection.ORIGIN
    return None


def token_body(issued: Issued, *, auth: AuthBase[Any]) -> dict[str, Any]:
    """The answer of a token login, in the shape of RFC 6749 section 5.1."""
    body: dict[str, Any] = {
        "access_token": issued.token,
        "token_type": "bearer",
    }
    ends = as_utc(issued.expires_at)
    if ends is not None:
        left = (ends - auth_now(auth)).total_seconds()
        body["expires_in"] = max(0, math.ceil(left))
    if issued.refresh_token is not None:
        body["refresh_token"] = issued.refresh_token
    return body


def session_cookie_attributes(settings: BrowserSettings) -> dict[str, Any]:
    return {
        "path": settings.cookie_path,
        "domain": settings.cookie_domain,
        "secure": settings.cookie_secure,
        "samesite": settings.cookie_samesite,
    }


def set_browser_session_cookies(
    response: Response,
    *,
    settings: BrowserSettings,
    cookie_name: str,
    issued: Issued,
    policy: Session,
) -> None:
    attributes = session_cookie_attributes(settings)
    max_age = int(policy.absolute.total_seconds())
    response.set_cookie(
        cookie_name,
        issued.token,
        max_age=max_age,
        httponly=True,
        **attributes,
    )
    if settings.csrf:
        response.set_cookie(
            settings.csrf_cookie_name,
            csrf_token(issued.token),
            max_age=max_age,
            httponly=False,
            **attributes,
        )


def clear_browser_session_cookies(
    response: Response,
    *,
    settings: BrowserSettings,
    cookie_name: str,
    skip_names: AbstractSet[str] = frozenset(),
) -> None:
    """Expire the session cookie (and CSRF cookie when enabled) with matching attributes."""
    attributes = session_cookie_attributes(settings)
    if cookie_name not in skip_names:
        response.delete_cookie(cookie_name, httponly=True, **attributes)
    if settings.csrf and settings.csrf_cookie_name not in skip_names:
        response.delete_cookie(
            settings.csrf_cookie_name, httponly=False, **attributes
        )

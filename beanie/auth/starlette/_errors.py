"""Handlers by class for a Starlette or FastAPI app: the registry of the
framework looks a handler up along the `__mro__` of the error, so the exact
class wins and a user adds their own the usual way,
`app.add_exception_handler(ErrorClass, handler)`. Starlette is all it needs,
so an app without FastAPI uses it too."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, cast

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import (
    ASGIApp,
    ExceptionHandler,
    Message,
    Receive,
    Scope,
    Send,
)
from starlette.websockets import WebSocket

from beanie.auth._browser import BrowserSettings
from beanie.auth._web import (
    STALE_COOKIES_SCOPE_KEY,
    clear_browser_session_cookies,
)
from beanie.exceptions import (
    AuthRefusedError,
    AuthServiceUnavailableError,
    BeanieError,
    DocumentNotFoundError,
    RevisionConflictError,
)
from beanie.web._describe import (
    PublicAnswer,
    describe,
    describe_hidden,
    describe_refusal,
)

log = logging.getLogger("beanie.web")


# the classes whose text is shown, with the status
EXACT: dict[type[BeanieError], int] = {
    RevisionConflictError: 409,
    DocumentNotFoundError: 404,
}
# every other Beanie error: 500, the text only in the log
FALLBACK: tuple[type[BeanieError], ...] = (BeanieError,)


def refusal_response(error: PublicAnswer) -> JSONResponse:
    """The status, the headers and the body come from the class of the error:
    `{"detail": {"message", "hint", "code"}}`. The handler below and the
    `on_error` of the Starlette backend use this one function, so both give
    the same answer."""
    return JSONResponse(
        {"detail": describe_refusal(error)},
        status_code=error.status,
        headers=error.response_headers(),
    )


def _exact(status: int) -> Callable[[Request, Exception], Response]:
    def handle(request: Request, error: Exception) -> Response:
        # registered for BeanieError classes only: the registry looks the
        # handler up along the classes of the error
        shown = cast("BeanieError", error)
        return JSONResponse({"detail": describe(shown)}, status_code=status)

    return handle


async def _refusal(request: Any, error: Exception) -> Response | None:
    """A refusal of a person or a client, or an outside service that is gone:
    the status, the public text and the headers belong to its class
    (`beanie.auth`), never the text of the error. The registry looks the
    handler up along the classes of the error, so it is one of the two.
    On a WebSocket connection, close the handshake cleanly with 1008 (Policy
    Violation) instead of writing an HTTP response."""
    if isinstance(request, WebSocket):
        await request.close(code=1008)
        return None
    return refusal_response(cast("PublicAnswer", error))


def _fallback(request: Request, error: Exception) -> Response:
    beanie_error = cast("BeanieError", error)
    log.error(
        "%s on %s %s: %s",
        type(error).__name__,
        request.method,
        request.url.path,
        beanie_error,
        exc_info=beanie_error,
    )
    return JSONResponse(
        {"detail": describe_hidden(beanie_error)}, status_code=500
    )


def _existing_set_cookie_names(
    headers: list[tuple[bytes, bytes]],
) -> set[str]:
    return {
        value.decode("latin-1").partition("=")[0].strip()
        for name, value in headers
        if name.lower() == b"set-cookie"
    }


class _StaleCookieClearMiddleware:
    """Append Set-Cookie deletion headers for stale session cookies flagged during auth."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_clear(message: Message) -> None:
            if message["type"] == "http.response.start":
                stale: list[tuple[str, BrowserSettings]] | None = scope.get(
                    STALE_COOKIES_SCOPE_KEY
                )
                if stale:
                    headers = list(message.get("headers", ()))
                    existing = _existing_set_cookie_names(headers)
                    scratch = Response()
                    for cookie_name, settings in stale:
                        clear_browser_session_cookies(
                            scratch,
                            settings=settings,
                            cookie_name=cookie_name,
                            skip_names=existing,
                        )
                        existing.add(cookie_name)
                        if settings.csrf:
                            existing.add(settings.csrf_cookie_name)
                    extra = [
                        (name, value)
                        for name, value in scratch.raw_headers
                        if name == b"set-cookie"
                    ]
                    if extra:
                        message = {**message, "headers": [*headers, *extra]}
            await send(message)

        await self.app(scope, receive, send_with_clear)


def add_beanie_error_handlers(app: Starlette) -> None:
    """Register the answers to Beanie errors on a Starlette or FastAPI app:
    409 for a revision conflict, 404 for a missing document, for a refusal of
    `beanie.auth` the status, the public text and the headers of its class
    (429 with `Retry-After` for too many attempts, 401 with
    `WWW-Authenticate` for a login that is refused, 503 for an outside service
    that is gone), and 500 without the text for any other `BeanieError` (the
    full text goes to the log `beanie.web`). The body is
    `{"detail": {"message", "hint", "code"}}`. Add your own handler for a more
    exact class the usual way; it wins by itself.
    The routers and the guards of `beanie.auth` raise these errors and have
    no other way to answer, so call this once on the app that includes
    them."""
    for cls, status in EXACT.items():
        app.add_exception_handler(cls, _exact(status))
    refusal_handler = cast("ExceptionHandler", _refusal)
    app.add_exception_handler(AuthRefusedError, refusal_handler)
    app.add_exception_handler(AuthServiceUnavailableError, refusal_handler)
    for cls in FALLBACK:
        app.add_exception_handler(cls, _fallback)
    if not any(
        middleware.cls is _StaleCookieClearMiddleware
        for middleware in app.user_middleware
    ):
        app.add_middleware(_StaleCookieClearMiddleware)

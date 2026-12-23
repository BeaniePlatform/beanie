"""
The Starlette side of an `Auth`.

    app = Starlette(
        routes=[...],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )

    @requires("post:update")
    async def edit(request):
        request.user    # the person, with the fields of your own user model
        request.auth    # the credentials, with the principal of the request

`requires` asks the core (`auth.can`), so a role like `orders*:read` works.
It is not the `requires` of Starlette, which compares with a fixed list of
scopes.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from enum import StrEnum
from typing import Any, TypeVar, cast
from urllib.parse import urlencode

from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    AuthenticationError,
    BaseUser,
    UnauthenticatedUser,
)
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import NoMatchFound

from beanie._odm.utils.error_text import public_text
from beanie.auth._address import client_address
from beanie.auth._backends import (
    RequestInfo,
    challenge,
)
from beanie.auth._browser import (
    BrowserSettings,
    validate_browser_cookie_names,
)
from beanie.auth._core import Auth
from beanie.auth._permissions import _NO_OBJECT
from beanie.auth._result import AuthResult, Identified
from beanie.auth._same_origin import warn_check_is_off
from beanie.auth._web import (
    check_ambient_browser_request,
    check_browser_request,
    record_stale_cookie,
    refusal_of,
    stale_cookie_of,
)
from beanie.auth.starlette._errors import refusal_response
from beanie.exceptions import (
    AuthRefusedError,
    AuthServiceUnavailableError,
    AuthSetupError,
    CSRFRejectedError,
    NotAllowedError,
    UnauthenticatedError,
)

F = TypeVar("F", bound=Callable[..., Any])
_REQUEST_PARAMETER_HINT = (
    "Use a parameter named request, including for a WebSocket connection."
)


class _RefusedAuthenticationError(AuthenticationError):
    """
    A credential that was sent and refused (or a limit, or a provider that
    does not answer): Starlette's authentication middleware catches it and
    `on_error` answers with `refusal`, the error of `beanie.auth` that tells
    the status, the text and the headers.
    """

    def __init__(
        self, refusal: AuthRefusedError | AuthServiceUnavailableError
    ) -> None:
        super().__init__(str(refusal))
        self.refusal = refusal


class AuthUser(BaseUser):
    """
    The user of a request. It carries what Starlette expects
    (`is_authenticated`, `display_name`, `identity`), and `user.user` is the
    document of your own user model: read your fields from it
    (`request.user.user.company`). Nothing else is forwarded to the document.
    """

    def __init__(
        self,
        principal: AuthResult[Any],
        name_of: Callable[[Any], str] | None = None,
    ) -> None:
        self.principal = principal
        self.user = principal.user
        self._name_of = name_of

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def display_name(self) -> str:
        if self._name_of is not None:
            return self._name_of(self.user)
        return str(self.user.id)

    @property
    def identity(self) -> str:
        return str(self.user.id)


class Credentials(AuthCredentials):
    """
    `request.auth`: the principal of the request (None for nobody), how the
    person came in (`method`, like `session` or `api`), and the `Auth` that
    `requires` asks. The scopes are the right names of the limit of the
    token, plus `authenticated`.
    """

    def __init__(
        self,
        auth: Auth[Any],
        principal: AuthResult[Any] | None = None,
    ) -> None:
        limit = principal.limit if principal else None
        scopes = [r.value for r in limit.rights] if limit else []
        if principal is not None:
            scopes.append("authenticated")
        super().__init__(scopes)
        self.auth = auth
        self.principal = principal

    @property
    def method(self) -> str | None:
        return self.principal.method if self.principal else None


def request_info(conn: HTTPConnection) -> RequestInfo:
    return RequestInfo(
        headers=dict(conn.headers),
        cookies=dict(conn.cookies),
        address=client_address(conn),
    )


def connection_context(
    conn: HTTPConnection,
) -> tuple[str, str | None, tuple[str, ...]]:
    """Return `(scheme, method, websocket_origins)` for an HTTP or WebSocket
    connection so Starlette and FastAPI enforce identical browser rules."""
    websocket = conn.scope["type"] == "websocket"
    raw_scheme = conn.scope.get("scheme", "http")
    scheme = "https" if raw_scheme in ("https", "wss") else "http"
    method = None if websocket else conn.scope["method"]
    origins = tuple(conn.headers.getlist("origin")) if websocket else ()
    return scheme, method, origins


class StarletteBackend(AuthenticationBackend):
    """
    The backend for `AuthenticationMiddleware`. Whoever the backends of the
    `Auth` identify (cookie, bearer, basic, header) is `request.user`.
    Nobody gives the anonymous user of Starlette.
    """

    def __init__(
        self,
        auth: Auth[Any],
        *,
        browser_settings: BrowserSettings | None = None,
        name_of: Callable[[Any], str] | None = None,
    ) -> None:
        self.auth = auth
        self._browser_settings = browser_settings or BrowserSettings()
        validate_browser_cookie_names(self._browser_settings, auth)
        if not self.same_origin:
            warn_check_is_off("StarletteBackend")
        self.name_of = name_of

    @property
    def csrf(self) -> bool:
        return self._browser_settings.csrf

    @property
    def same_origin(self) -> bool:
        return self._browser_settings.same_origin

    @property
    def allowed_origins(self) -> tuple[str, ...]:
        return self._browser_settings.allowed_origins

    @property
    def csrf_header_name(self) -> str:
        return self._browser_settings.csrf_header_name

    def _refuse(self, identified: Identified[Any]) -> None:
        refusal = refusal_of(identified, self.auth.backends)
        if refusal is not None:
            raise _RefusedAuthenticationError(refusal)

    async def authenticate(
        self, conn: HTTPConnection
    ) -> tuple[AuthCredentials, BaseUser]:
        info = request_info(conn)
        scheme, method, websocket_origins = connection_context(conn)
        pre_rejection = check_ambient_browser_request(
            self._browser_settings,
            self.auth.backends,
            info,
            scheme=scheme,
            method=method,
        )
        if pre_rejection is not None:
            message, hint = pre_rejection.value
            raise CSRFRejectedError(message, hint=hint)
        identified = await self.auth.identify(info)
        stale_cookie = stale_cookie_of(identified)
        if stale_cookie is not None:
            record_stale_cookie(
                conn.scope,
                cookie_name=stale_cookie,
                settings=self._browser_settings,
            )
        self._refuse(identified)
        principal = identified.principal
        if principal is None:
            # the anonymous user, but the request still knows its Auth, so a
            # guard can answer 401 with the right challenge
            return Credentials(self.auth), UnauthenticatedUser()
        rejection = check_browser_request(
            self._browser_settings,
            principal,
            info,
            method=method,
            scheme=scheme,
            websocket_origins=websocket_origins,
        )
        if rejection is not None:
            message, hint = rejection.value
            raise CSRFRejectedError(message, hint=hint)
        return Credentials(self.auth, principal), AuthUser(
            principal, self.name_of
        )


def on_error(conn: HTTPConnection, error: Exception) -> Response:
    """
    Return 429 for a throttle refusal, 403 for a CSRF or same-origin refusal,
    and 401 for other authentication errors in `AuthenticationMiddleware`.
    """
    if isinstance(error, _RefusedAuthenticationError):
        return refusal_response(error.refusal)
    if isinstance(error, AuthRefusedError):
        return refusal_response(error)
    return PlainTextResponse(public_text(error), status_code=401)


# -- rights ---------------------------------------------------------------


def _credentials(request: HTTPConnection) -> Credentials | None:
    found = request.scope.get("auth")
    return found if isinstance(found, Credentials) else None


async def acan(
    request: HTTPConnection, right: StrEnum, obj: Any = _NO_OBJECT
) -> bool:
    """Whether the person of the request may do this; nobody may not."""
    credentials = _credentials(request)
    if credentials is None or credentials.principal is None:
        return False
    if obj is _NO_OBJECT:
        return bool(await credentials.auth.acan(credentials.principal, right))
    return bool(await credentials.auth.acan(credentials.principal, right, obj))


def requires(
    right: StrEnum,
    *,
    redirect: str | None = None,
    status_code: int = 403,
) -> Callable[[F], F]:
    """
    Guard an endpoint: it runs only when the person's roles and the scopes of
    their token allow `right`. Unauthenticated page requests redirect
    to the named route in `redirect` with the original path and query in
    `next` when a redirect is configured. Otherwise they get 401. A person
    without permission gets `status_code`. Name the request or WebSocket
    connection parameter `request`. Use `await acan(request, right, obj)`
    inside the handler for a rule that needs the object.
    """

    def decorate(function: F) -> F:
        position = _request_position(function)
        is_async = _is_async(function)

        async def check(request: Request) -> Response | None:
            credentials = _credentials(request)
            if credentials is None or credentials.principal is None:
                if redirect is not None:
                    try:
                        where = str(request.url_for(redirect))
                    except NoMatchFound as error:
                        raise AuthSetupError(
                            f"requires() cannot resolve the redirect route {redirect!r}",
                            hint="Set redirect to a route name that resolves without path parameters.",
                        ) from error
                    url = request.url
                    destination = (
                        f"{url.path}?{url.query}" if url.query else url.path
                    )
                    query = urlencode({"next": destination})
                    return RedirectResponse(
                        f"{where}?{query}", status_code=303
                    )
                if credentials is None:
                    raise UnauthenticatedError()
                raise UnauthenticatedError(
                    challenge(credentials.auth.backends)
                )
            if not await credentials.auth.acan(credentials.principal, right):
                raise NotAllowedError(status_code)
            return None

        @functools.wraps(function)
        async def guarded(*args: Any, **kwargs: Any) -> Any:
            refused = await check(_find_request(position, args, kwargs))
            if refused is not None:
                return refused
            if is_async:
                return await function(*args, **kwargs)
            # Starlette runs a plain function in a thread pool; so do we,
            # or one slow handler would stop every request
            result = await run_in_threadpool(function, *args, **kwargs)
            return await result if inspect.isawaitable(result) else result

        return cast("F", guarded)

    return decorate


def _is_async(function: Callable[..., Any]) -> bool:
    """Whether calling this gives a coroutine: a function, a partial of one,
    or an object whose `__call__` is one."""
    while isinstance(function, functools.partial):
        function = function.func
    return inspect.iscoroutinefunction(
        function
    ) or inspect.iscoroutinefunction(type(function).__call__)


def _request_position(function: Callable[..., Any]) -> int:
    parameters = list(inspect.signature(function).parameters)
    if "request" not in parameters:
        raise AuthSetupError(
            "a function guarded by requires() needs a parameter named request",
            hint=_REQUEST_PARAMETER_HINT,
        )
    return parameters.index("request")


def _find_request(
    position: int, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> Request:
    if "request" in kwargs:
        return cast("Request", kwargs["request"])
    if position >= len(args):
        raise AuthSetupError(
            "a function guarded by requires() was called without its request",
            hint=_REQUEST_PARAMETER_HINT,
        )
    return cast("Request", args[position])

"""
The front door of the admin panel.

One ASGI layer in front of everything, including the static files and the
error pages. It does the same checks however the panel is run, and only the
way of knowing who asks differs:

- local: the start key, in a cookie that only this origin sends,
- server: a signed session cookie made at login (see sessions.py),
- embedded: a function the host site gives, which looks at its own login.

The checks are: the Host header (when names are listed), who is asking, for a
request that changes something its origin and the CSRF token of the person,
and the security headers on every response, error pages included.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Collection
from typing import Any, Protocol
from urllib.parse import parse_qsl

from starlette.requests import cookie_parser

from beanie._checks import check_list
from beanie._net import has_repeated_host_or_origin, hostname, is_loopback
from beanie._probes import PROBE_PATHS
from beanie.auth._same_origin import same_origin
from beanie.auth.csrf import _tokens_equal, csrf_token
from beanie.exceptions import AdminSettingsError
from beanie.exceptions._admin import AuthUnavailableError
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access._principal import Principal

log = logging.getLogger("beanie.platform.admin")

COOKIE = "beanie_admin"
TAG_CHARS = 10  # the length of the tag a store puts into its cookie names
CSRF_HEADER = "x-csrf-token"
SCOPE_PRINCIPAL = "beanie_principal"
SCOPE_CSRF = "beanie_csrf_token"
SCOPE_RENEW = "beanie_renew"
OPEN_PATHS = frozenset(PROBE_PATHS)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_BODY = 2 * 1024 * 1024  # the largest request body the panel reads
# the one route that takes a file (the import of a notebook) reads more, and
# only after the checks of the request (token, sign in) have passed: the upload
# limit of the notebook limits and the room of the form around the file
FORM_ROOM = 1024 * 1024
IMPORT_PATH = "/notebook/import"

CSP = "; ".join(
    [
        "default-src 'self'",
        "img-src 'self' data:",
        "style-src 'self'",
        "script-src 'self'",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "object-src 'none'",
    ]
)

HEADERS = (
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
)

HSTS_NAME = b"strict-transport-security"
HSTS_VALUE = b"max-age=31536000"

BLOCKED_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Beanie admin</title></head>
<body>
<h1>Open the address printed at start</h1>
<p>This panel only answers a browser that was given the start key. Use the
full address that <code>beanie admin</code> printed, including
<code>?key=...</code>.</p>
</body></html>
"""


Headers = dict[str, str]


def cookie_in(headers: Headers, name: str) -> str | None:
    """The value of the cookie `name` in a request, or None. The one reader of
    the cookies of the panel: it reads the header as the browsers write it
    (Starlette's parser), so a cookie of another application on the same host
    (a value with a space, a name without `=`) never hides ours."""
    return cookie_parser(headers.get("cookie", "")).get(name)


def cookie_name(base: str, tag: str) -> str:
    """The name of a cookie of one panel: the browser keeps cookies per host
    name, not per port, so two panels on one host name must not share a name.
    The ONE place that builds the name from the base name and the tag of the
    panel (the port of a local panel, `store_tag` of a panel with a store)."""
    return f"{base}_{tag}"


def port_tag(scope: Any) -> str:
    """The tag of a local panel: the port this request came in on."""
    server = scope.get("server")
    return str(server[1]) if server and server[1] else "0"


def store_tag(database: str, service_collection: str) -> str:
    """The tag of a panel that keeps its sessions in a database: all the
    instances of one panel (same database, same service collection) share one
    cookie name, so a person stays logged in on whichever instance answers."""
    text = f"{database}\0{service_collection}"
    return hashlib.sha256(text.encode()).hexdigest()[:TAG_CHARS]


class Authenticator(Protocol):
    """The part of the guard that differs: how a person is recognised."""

    public: frozenset[str]  # paths open to everyone (the login page)
    public_prefixes: tuple[str, ...]  # folders open to everyone (assets)
    public_csrf: str | None  # the token the public forms send, if any

    async def identify(self, scope: Any, headers: Headers) -> Principal | None:
        """Who is asking, or None. Sets `SCOPE_CSRF` and `SCOPE_RENEW` on
        `scope` when the request carries a CSRF token or renews its cookie.
        Raises AuthUnavailableError when that cannot be found out right now,
        so the guard answers 503."""
        ...

    async def refuse(self, scope: Any, headers: Headers) -> Any: ...


def import_body(limits: NotebookLimits) -> int:
    """The body of the import route: the file and the room of the form."""
    return limits.max_upload + FORM_ROOM


def body_limit(scope: Any, limits: NotebookLimits) -> int:
    """The largest body this request may bring: wide for the import route
    alone, told by the path below the mount point of the panel."""
    relative = scope["path"].removeprefix(scope.get("root_path", "")) or "/"
    if scope["method"] == "POST" and relative == IMPORT_PATH:
        return import_body(limits)
    return MAX_BODY


class Guard:
    def __init__(
        self,
        app: Any,
        auth: Authenticator,
        allowed_hosts: Collection[str] = (),
        hsts: bool = False,
        *,
        loopback_only: bool = False,
        limits: NotebookLimits,
    ) -> None:
        self.app = app
        self._limits = limits
        self._auth = auth
        self._hsts = hsts
        check_list(
            "allowed_hosts",
            allowed_hosts,
            AdminSettingsError,
            example="localhost",
        )
        self._hosts = frozenset(host.lower() for host in allowed_hosts)
        self._loopback_only = loopback_only

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self.app(scope, receive, send)
            return
        renew: list[str] = []

        async def guarded_send(message: Any) -> None:
            if message["type"] == "http.response.start":
                names = {name for name, _ in message.get("headers", [])}
                headers = list(message.get("headers", []))
                headers.extend(h for h in HEADERS if h[0] not in names)
                if self._hsts and HSTS_NAME not in names:
                    headers.append((HSTS_NAME, HSTS_VALUE))
                if b"cache-control" not in names:
                    headers.append((b"cache-control", b"no-store"))
                headers.extend((b"set-cookie", c.encode()) for c in renew)
                message = {**message, "headers": headers}
            await send(message)

        if has_repeated_host_or_origin(scope["headers"]):
            await _text(400, "a request with two Host or two Origin headers")(
                scope, receive, guarded_send
            )
            return
        headers = {
            k.decode("latin-1"): v.decode("latin-1")
            for k, v in scope["headers"]
        }
        refused = await self._refuse(scope, headers, renew)
        if refused is not None:
            await refused(scope, receive, guarded_send)
            return
        limit = body_limit(scope, self._limits)
        declared = headers.get("content-length")
        if declared is not None and (
            not (declared.isascii() and declared.isdigit())
            or len(declared) > 18
            or int(declared) > limit
        ):
            await _text(413, "the request is too large")(
                scope, receive, guarded_send
            )
            return
        seen = 0
        cut = False

        async def counted_receive() -> Any:
            nonlocal seen, cut
            message = await receive()
            if message["type"] == "http.request" and not cut:
                seen += len(message.get("body", b""))
                if seen > limit:
                    # Answer now and tell the application the client is gone,
                    # so it stops reading; what it says after that is dropped.
                    cut = True
                    await _text(413, "the request is too large")(
                        scope, receive, guarded_send
                    )
                    return {"type": "http.disconnect"}
            return message

        async def watching_send(message: Any) -> None:
            if not cut:
                await guarded_send(message)

        await self.app(scope, counted_receive, watching_send)

    # ------------------------------------------------------------- the checks

    async def _refuse(
        self, scope: Any, headers: Headers, renew: list[str]
    ) -> Any:
        host = hostname(headers.get("host", ""))
        if self._hosts:
            allowed = host in self._hosts
        else:
            allowed = not self._loopback_only or is_loopback(host)
        if not allowed:
            return _text(421, "this host name is not allowed")
        path = scope["path"]
        relative = path.removeprefix(scope.get("root_path", "")) or "/"
        if relative in OPEN_PATHS:
            return None
        if relative in self._auth.public or relative.startswith(
            self._auth.public_prefixes
        ):
            if scope["method"] not in SAFE_METHODS:
                return self._check_origin_and_token(
                    scope, headers, self._auth.public_csrf
                )
            return None
        scope.pop(SCOPE_CSRF, None)
        scope.pop(SCOPE_RENEW, None)
        try:
            principal = await self._auth.identify(scope, headers)
        except AuthUnavailableError as error:
            log.warning(
                "login check unavailable (503): %s",
                error.message,
            )
            return _text(
                503, "the login cannot be checked now, try again in a moment"
            )
        if principal is None:
            return await self._auth.refuse(scope, headers)
        scope[SCOPE_PRINCIPAL] = principal
        renew_cookie = scope.get(SCOPE_RENEW)
        if renew_cookie:
            renew.append(renew_cookie)
        if scope["method"] not in SAFE_METHODS:
            return self._check_origin_and_token(
                scope, headers, scope.get(SCOPE_CSRF) or None
            )
        return None

    @staticmethod
    def _check_origin_and_token(
        scope: Any, headers: Headers, expected: str | None
    ) -> Any:
        """The rule of beanie.auth: the page must be `scheme://host` of this
        request, scheme from the ASGI scope (a server behind a proxy that
        ends TLS must be told to trust its headers)."""
        if not same_origin(
            headers,
            scheme=scope.get("scheme", "http"),
            host=headers.get("host", ""),
        ):
            if headers.get("origin") is not None:
                return _text(403, "cross-origin requests are not allowed")
            return _text(403, "cross-site requests are not allowed")
        if expected is None:
            return None
        if not _tokens_equal(headers.get(CSRF_HEADER, ""), expected):
            return _text(403, "the CSRF token is missing or wrong")
        return None


# ---------------------------------------------------------------- local mode


class KeyAuth:
    """Local mode: whoever holds the start key is the one person."""

    public: frozenset[str] = frozenset()
    public_prefixes: tuple[str, ...] = ()
    public_csrf: str | None = None

    def __init__(self, key: str) -> None:
        if not key:
            raise AdminSettingsError(
                "the panel needs a key: an empty key would let everybody in",
                hint="Give the panel a key, for example key=secrets.token_urlsafe(32).",
            )
        self._key = key
        self._csrf = csrf_token(key)

    async def identify(self, scope: Any, headers: Headers) -> Principal | None:
        given = cookie_in(headers, cookie_name(COOKIE, port_tag(scope)))
        if given and _tokens_equal(given, self._key):
            scope[SCOPE_CSRF] = self._csrf
            return Principal.owner().model_copy(update={"session": self._csrf})
        return None

    async def refuse(self, scope: Any, headers: Headers) -> Any:
        text = scope.get("query_string", b"").decode("utf-8", "replace")
        given = dict(parse_qsl(text)).get("key", "")
        if given and _tokens_equal(given, self._key):
            cookie_path = scope.get("root_path") or "/"
            name = cookie_name(COOKIE, port_tag(scope))
            cookie = (
                f"{name}={self._key}; Path={cookie_path}; HttpOnly; "
                "SameSite=Strict"
            )
            return respond(
                303,
                b"",
                [
                    (b"location", (scope["path"] or "/").encode()),
                    (b"set-cookie", cookie.encode()),
                ],
            )
        return page(401, BLOCKED_PAGE)


class Protection(Guard):
    """The guard of the local mode: the start key and loopback host names."""

    def __init__(
        self,
        app: Any,
        key: str,
        allowed_hosts: Collection[str] = (),
        *,
        limits: NotebookLimits,
    ) -> None:
        super().__init__(
            app,
            KeyAuth(key),
            allowed_hosts,
            loopback_only=True,
            limits=limits,
        )


# ----------------------------------------------------------------- responses


def respond(
    status: int, body: bytes, headers: list[tuple[bytes, bytes]]
) -> Any:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})

    return app


def _text(status: int, message: str) -> Any:
    return respond(
        status,
        message.encode(),
        [(b"content-type", b"text/plain; charset=utf-8")],
    )


def page(status: int, html: str) -> Any:
    return respond(
        status,
        html.encode(),
        [(b"content-type", b"text/html; charset=utf-8")],
    )


def redirect(location: str, *cookies: str) -> Any:
    return respond(
        303,
        b"",
        [
            (b"location", location.encode()),
            *((b"set-cookie", c.encode()) for c in cookies),
        ],
    )

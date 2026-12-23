"""
Sessions of the server mode: who is logged in, for how long, and how often a
wrong password may be tried.

A session is a row of the auth core (`beanie.auth`), and the cookie holds only
its secret. It ends when its time is up (idle or absolute), when the person
logs out, when their password changes, and the moment their user is deleted
or made inactive, because every request looks the session up. The role is
read again on every request, so a lowered role applies at once.

Wrong passwords are counted by the throttle of the auth core, in the
database, so every panel on that database shares the count.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

from pymongo.errors import PyMongoError

from beanie.auth._secrets import MIN_SECRET, Secrets
from beanie.exceptions import AdminSettingsError, AuthUnavailableError
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._principal import COOKIE, PANEL, Principal
from beanie.platform.admin._security import (
    SCOPE_CSRF,
    Headers,
    cookie_in,
    cookie_name,
    redirect,
    respond,
)

SESSION_COOKIE = "beanie_admin_session"
LOGIN_PATH = "/login"


def admin_secrets(secret: str | Secrets) -> Secrets:
    """Normalise a panel secret to `Secrets`, enforcing `MIN_SECRET` bytes."""
    if isinstance(secret, Secrets):
        return secret
    if len(secret.encode("utf-8")) < MIN_SECRET:
        raise AdminSettingsError(
            f"the secret needs at least {MIN_SECRET} bytes",
            hint="Give a longer secret, for example secrets.token_urlsafe(32).",
        )
    return Secrets(current=secret)


def csrf_for(secret: str | Secrets, nonce: str) -> str:
    """The form token of one session; `nonce` is the id of the session."""
    key = admin_secrets(secret).derive("admin.csrf")
    return hmac.new(key, nonce.encode(), hashlib.sha256).hexdigest()


def session_key(session_id: str) -> str:
    """What the panel keeps for one session (the chat, the typed keys) is
    found under this value. It comes from the id of the session alone, never
    from the secret of the panel, so a change of the secret does not lose
    what was kept. A hash of the id: it does not give the id back, and it is
    not the CSRF token, which is derived from the secret."""
    return hashlib.sha256(
        b"beanie.admin.session\0" + session_id.encode()
    ).hexdigest()


def login_csrf(secret: str | Secrets) -> str:
    """The token of the login form, before anyone is logged in."""
    key = admin_secrets(secret).derive("admin.login")
    return hmac.new(key, b"login", hashlib.sha256).hexdigest()


def session_cookie_name(*, secure: bool, path: str, tag: str) -> str:
    """The name of the session cookie. Over HTTPS at the root of the site it
    is a `__Host-` cookie: the browser then takes it only from this host, with
    `Secure` and `Path=/` and no `Domain`, so a sibling site cannot plant or
    shadow it. Under a path prefix the browser refuses that name, so the
    plain one is used. `tag` tells the panels of one host name apart."""
    name = cookie_name(SESSION_COOKIE, tag)
    if secure and path == "/":
        return f"__Host-{name}"
    return name


def cookie_header(
    value: str, *, path: str, secure: bool, tag: str, expire: bool = False
) -> str:
    parts = [
        f"{session_cookie_name(secure=secure, path=path, tag=tag)}={value}",
        f"Path={path}",
        "HttpOnly",
        "SameSite=Strict",
    ]
    if secure:
        parts.append("Secure")
    if expire:
        parts.append("Max-Age=0")
    return "; ".join(parts)


def session_secret(
    headers: Headers, *, secure: bool, path: str, tag: str
) -> str | None:
    """The secret of the session in a request's cookie, if there is one."""
    return cookie_in(
        headers, session_cookie_name(secure=secure, path=path, tag=tag)
    )


# ------------------------------------------------------------- the guard side


class SessionAuth:
    """Server mode: a person is whoever holds a valid session."""

    public: frozenset[str] = frozenset({LOGIN_PATH})
    public_prefixes: tuple[str, ...] = ("/static/",)

    def __init__(
        self,
        accounts: Callable[[], Awaitable[Accounts]],
        secret: str | Secrets,
        *,
        secure: bool,
        tag: str,
    ) -> None:
        self._accounts = accounts
        self._secret = admin_secrets(secret)
        self._secure = secure
        self.tag = tag
        self.public_csrf: str | None = login_csrf(self._secret)

    @property
    def secure(self) -> bool:
        return self._secure

    def cookie_path(self, scope: Any) -> str:
        return scope.get("root_path") or "/"

    async def identify(self, scope: Any, headers: Headers) -> Principal | None:
        secret = session_secret(
            headers,
            secure=self._secure,
            path=self.cookie_path(scope),
            tag=self.tag,
        )
        if secret is None:
            return None
        try:
            accounts = await self._accounts()
            session = await accounts.find_session(secret)
        except PyMongoError as error:
            # not "nobody": a short failure of the database must not log
            # everybody out, so the guard answers 503 and keeps the cookie
            raise AuthUnavailableError(
                "the store of the sessions did not answer, so it is not known "
                "who is asking",
                hint="Try again in a moment; nobody was logged out.",
                code="sessions_unavailable",
            ) from error
        if session is None:
            return None
        scope[SCOPE_CSRF] = csrf_for(self._secret, session.session_id)
        return Principal.of(
            session.user.name,
            session.roles,
            user_id=session.user.id,
            source=PANEL,
            entered=COOKIE,
            session=session_key(session.session_id),  # one login, one key
        )

    async def refuse(self, scope: Any, headers: Headers) -> Any:
        prefix = scope.get("root_path", "")
        relative = scope["path"].removeprefix(prefix) or "/"
        if relative.startswith("/api/") or scope["method"] != "GET":
            return respond(
                401,
                b'{"error": "log in first"}',
                [(b"content-type", b"application/json")],
            )
        target = relative
        query = scope.get("query_string", b"").decode("utf-8", "replace")
        if query:
            target += "?" + query
        had = session_secret(
            headers,
            secure=self._secure,
            path=self.cookie_path(scope),
            tag=self.tag,
        )
        return redirect(
            f"{prefix}{LOGIN_PATH}?next={quote(target, safe='')}",
            # only a cookie of this panel is ended: a request without one has
            # nothing to end
            *(
                ()
                if had is None
                else (
                    cookie_header(
                        "",
                        path=self.cookie_path(scope),
                        secure=self._secure,
                        tag=self.tag,
                        expire=True,
                    ),
                )
            ),
        )

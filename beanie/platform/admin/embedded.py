"""
The panel inside another site: the site decides who is logged in.

The host gives `create_admin_app` a function of the request that returns a
`Principal`, or None when nobody is logged in. The panel keeps no logins of
its own then; it only needs a secret that belongs to the panel alone (never
the site's own), used to make the CSRF token of each person.

A site that uses `beanie.auth` does not have to write that function:
`resolver_from_auth(auth)` identifies the request with the site's own `Auth`
and gives the panel a `Principal` with the roles of the person (`Role` objects,
`AccessRole` for the ones that choose collections) and the limit of their
token. The administrator is the built-in object `ADMINISTRATOR` and nothing
else, and a token only narrows, as everywhere in the core.
"""

from __future__ import annotations

import hmac
import inspect
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

from starlette.requests import Request

from beanie._hash import stable_hash
from beanie._rights import Right
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    RequestInfo,
    Secrets,
)
from beanie.platform.access._principal import SITE, Principal
from beanie.platform.admin._panel_sessions import (
    PanelSessions,
    SessionSettings,
    check_login_url,
    cookie_header,
    csrf_token,
    require_embedded_user_id,
    sid_in,
)
from beanie.platform.admin._principal import listed_roles
from beanie.platform.admin._security import (
    SCOPE_CSRF,
    SCOPE_RENEW,
    Headers,
    respond,
)
from beanie.platform.admin._sessions import admin_secrets, session_key

Resolver = Callable[
    [Request], "Principal | None | Awaitable[Principal | None]"
]


def resolver_from_auth(
    auth: Auth[Any], *, name_of: Callable[[Any], str] | None = None
) -> Resolver:
    """
    A resolver for `create_admin_app(auth=...)` that uses the `Auth` of the
    site: whoever it identifies is a `Principal` of the panel. `name_of` gives
    the name shown in the panel and in its journal (the id of the user if not).
    The authorizer of the `Auth` must list its roles (a `roles` mapping of name
    to role); one that does not is refused here, once, with a hint.
    """
    held = listed_roles(auth.authorizer)

    async def resolve(request: Request) -> Principal | None:
        identified = await auth.identify(
            RequestInfo(
                headers=dict(request.headers),
                cookies=dict(request.cookies),
                address=request.client.host if request.client else None,
            )
        )
        found = identified.principal
        if found is None:
            return None
        user = found.user
        roles = tuple(
            held[name]
            for name in user.roles
            if name in held and user.is_active
        )
        if ADMINISTRATOR not in roles and auth.is_administrator(user):
            # an authorizer of the site's own says who is the administrator
            roles = (*roles, ADMINISTRATOR)
        return Principal.of(
            name_of(user) if name_of else str(user.id),
            roles,
            limit=found.limit,
            entered=SITE,
            user_id=str(user.id),
        )

    return resolve


class CallableAuth:
    """
    The embedded mode: the site says who a person is, the panel keeps its own
    session for them (`PanelSessions`): a random id in a cookie, the state on
    the server, and a CSRF token that belongs to the session. A request with
    a bearer token and no cookie is a client of the API: no session, no CSRF.
    """

    public: frozenset[str] = frozenset()
    public_prefixes: tuple[str, ...] = ()
    public_csrf: str | None = None

    def __init__(
        self,
        resolve: Resolver,
        secret: str | Secrets,
        sessions: Callable[[], Awaitable[PanelSessions]],
        settings: SessionSettings | None = None,
        *,
        tag: str,
        login_url: str | None = None,
    ) -> None:
        self._tag = tag
        self._resolve = resolve
        self._key = admin_secrets(secret).derive("admin.embedded-csrf")
        self._sessions = sessions
        self._settings = settings or SessionSettings()
        if login_url is not None:
            check_login_url(login_url)
        self._login_url = login_url

    async def identify(self, scope: Any, headers: Headers) -> Principal | None:
        found = self._resolve(Request(scope))
        user = await found if inspect.isawaitable(found) else found
        sid = sid_in(headers, self._tag)
        if user is None:
            if sid is not None:
                await (await self._sessions()).end(sid)
            return None
        require_embedded_user_id(user.name, user.user_id)
        if user.entered != SITE:
            user = user.model_copy(update={"entered": SITE})
        person = user.person_key
        sessions = await self._sessions()
        await sessions.note_notebook(
            person,
            user.holds(Right.NOTEBOOK),
            roles=user.roles,
            limit=user.limit,
        )
        if user.session is not None:
            # the site has its own session: no cookie and no row of ours
            scope[SCOPE_CSRF] = _site_csrf(self._key, user.session)
            return user.model_copy(
                update={"session": session_key(user.session)}
            )
        if sid is None and _bearer(headers):
            return user  # a client of the API: no session, no CSRF
        rights = stable_hash((user.roles, user.limit))
        session = await sessions.find(sid, person, rights) if sid else None
        if session is None:
            session = await sessions.start(person, rights)
            scope[SCOPE_RENEW] = cookie_header(
                session.sid,
                path=scope.get("root_path") or "/",
                secure=scope.get("scheme") == "https",
                same_site=self._settings.same_site,
                tag=self._tag,
            )
        scope[SCOPE_CSRF] = csrf_token(self._key, session.sid, session.nonce)
        return user.model_copy(update={"session": session_key(session.sid)})

    async def refuse(self, scope: Any, headers: Headers) -> Any:
        cookies: list[tuple[bytes, bytes]] = []
        sid = sid_in(headers, self._tag)
        if sid is not None:
            cookies.append(
                (
                    b"set-cookie",
                    cookie_header(
                        "",
                        path=scope.get("root_path") or "/",
                        secure=scope.get("scheme") == "https",
                        same_site=self._settings.same_site,
                        tag=self._tag,
                        end=True,
                    ).encode(),
                )
            )
        if self._login_url is not None:
            prefix = scope.get("root_path", "").rstrip("/")
            raw_path = scope["path"] or "/"
            relative = raw_path.removeprefix(prefix) or "/"
            if not (relative.startswith("/api/") or _prefers_json(headers)):
                full_path = (
                    raw_path
                    if not prefix
                    or raw_path == prefix
                    or raw_path.startswith(f"{prefix}/")
                    else f"{prefix}{raw_path}"
                )
                query = scope.get("query_string", b"").decode(
                    "utf-8", "replace"
                )
                target = f"{full_path}?{query}" if query else full_path
                sep = "&" if "?" in self._login_url else "?"
                destination = (
                    f"{self._login_url}{sep}next={quote(target, safe='')}"
                )
                if headers.get("hx-request", "").lower() == "true":
                    return respond(
                        200,
                        b"",
                        [(b"hx-redirect", destination.encode()), *cookies],
                    )
                if scope["method"] in ("GET", "HEAD"):
                    return respond(
                        303,
                        b"",
                        [(b"location", destination.encode()), *cookies],
                    )
        return respond(
            401,
            b"you are not logged in",
            [(b"content-type", b"text/plain; charset=utf-8"), *cookies],
        )


def _prefers_json(headers: Headers) -> bool:
    accept = headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


def _site_csrf(key: bytes, session_id: str) -> str:
    """The form token of a session of the site: derived from the secret."""
    return hmac.new(key, b"csrf\0" + session_id.encode(), "sha256").hexdigest()


def _bearer(headers: Headers) -> bool:
    return headers.get("authorization", "").lower().startswith("bearer ")


async def end_panel_session(app: Any, request: Any) -> bool:
    """
    End the session of the embedded panel that a request of the host belongs
    to, now. Call it from the logout of your site, with the app that
    `create_admin_app` returned and the request of the host. The panel would
    see the logout at the next request anyway (the site then says nobody);
    this ends it at once. Returns whether a session was found. The cookie of
    the browser is removed by the next request of the browser.
    """
    sid = sid_in(dict(request.headers), app.state.admin.cookie_tag())
    if sid is None:
        return False
    sessions = await app.state.admin.panel_sessions()
    return await sessions.end(sid)


async def end_panel_sessions(panel: Any, user_id: str) -> int:
    """
    End every embedded panel session and notebook-right record for `user_id`,
    now. Works from any route of the host site (including `/logout` outside
    the panel mount path, where the browser does not send the panel cookie).
    Returns the number of panel session rows removed.
    """
    sessions = await panel.state.admin.panel_sessions()
    return await sessions.end_all(user_id)


__all__ = [
    "CallableAuth",
    "end_panel_session",
    "end_panel_sessions",
    "resolver_from_auth",
]

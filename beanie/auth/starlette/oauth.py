"""
The routes of the login with a provider for Starlette. All the checks are in
`beanie.auth.oauth._service` and `beanie.auth.oauth._handlers`, this only turns
them into Starlette routes.

    from beanie.auth.starlette import (
        StarletteBackend,
        add_beanie_error_handlers,
        on_error,
    )
    from beanie.auth.starlette.oauth import oauth_routes

    routes = oauth_routes(auth, base_url="https://app.example.com")
    app = Starlette(routes=[*routes, ...], middleware=[Middleware(
        AuthenticationMiddleware, backend=StarletteBackend(auth), on_error=on_error)])
    add_beanie_error_handlers(app)

    GET  {prefix}/{provider}/login     the redirect to the provider
    GET  {prefix}/{provider}/callback  where the provider sends the person back
    POST {prefix}/{provider}/link      link another account (signed in, the
                                       password again): answers {"url": ...}
    POST {prefix}/{provider}/unlink    remove a linked account (signed in)
    POST {prefix}/{provider}/backchannel-logout
                                       the provider ends a session (only with
                                       `Auth(social=SocialSettings(logout_jti_model=...))`)

The `AuthenticationMiddleware` with `StarletteBackend` must be on the app: it
says who is signed in (link and unlink) and checks the CSRF token of the
link and unlink requests. Call `add_beanie_error_handlers(app)` from
`beanie.auth.starlette` on the Starlette app so domain refusals and other
Beanie errors raised by these routes serialize as structured JSON error
responses (`{"detail": {"message", "hint", "code"}}`).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from beanie.auth._browser import (
    BrowserSettings,
    validate_browser_cookie_names,
)
from beanie.auth._core import Auth
from beanie.auth._web import set_browser_session_cookies
from beanie.auth.oauth._handlers import OAuthHandlers
from beanie.auth.oauth._service import COOKIE_NAME, TTL, OAuthService


def oauth_routes(
    auth: Auth[Any],
    *,
    base_url: str,
    prefix: str = "/oauth",
    error_url: str = "/",
    policies: Iterable[str] = ("web",),
    ttl: timedelta = TTL,
    cookie_name: str = COOKIE_NAME,
    browser_settings: BrowserSettings | None = None,
) -> list[Route]:
    """
    The routes of the login with a provider. `base_url` is the public
    address of the app: the provider sends the person back to
    `base_url + prefix + /{provider}/callback`. `error_url` is where a
    failed login goes, with `?error=CODE` added. `policies` are the policies
    a client may ask for with `?policy=`; a policy that is not a session gets
    a JSON answer instead of a cookie. The cookie settings of the session cookie
    that a successful web login sets are those of `browser_settings`. Pass the
    same `browser_settings` to `StarletteBackend` and these routes to share the
    cookie and CSRF configuration across both. Call
    `add_beanie_error_handlers(app)` from `beanie.auth.starlette` on the
    Starlette app that mounts these routes so domain refusals serialize as
    structured JSON error responses.
    """
    settings = browser_settings or BrowserSettings()
    validate_browser_cookie_names(settings, auth)
    service = OAuthService(
        auth,
        base_url=base_url,
        prefix=prefix,
        ttl=ttl,
        cookie_name=cookie_name,
    )
    handlers = OAuthHandlers(
        auth,
        service,
        error_url=error_url,
        policies=policies,
        cookie_secure=settings.cookie_secure,
        set_session_cookies=lambda response, issued, policy: (
            set_browser_session_cookies(
                response,
                settings=settings,
                cookie_name=auth.cookie_name,
                issued=issued,
                policy=policy,
            )
        ),
    )

    def principal_of(request: Request) -> Any:
        return getattr(request.scope.get("auth"), "principal", None)

    async def login(request: Request) -> Response:
        return await handlers.login(
            request,
            request.path_params["provider"],
            policy=request.query_params.get("policy", "web"),
            next_url=request.query_params.get("next"),
        )

    async def callback(request: Request) -> Response:
        return await handlers.callback(
            request,
            request.path_params["provider"],
            principal=principal_of(request),
        )

    async def link(request: Request) -> Response:
        return await handlers.link(
            request,
            request.path_params["provider"],
            principal=principal_of(request),
            next_url=request.query_params.get("next"),
        )

    async def unlink(request: Request) -> Response:
        return await handlers.unlink(
            request,
            request.path_params["provider"],
            principal=principal_of(request),
        )

    async def backchannel_logout(request: Request) -> Response:
        return await handlers.backchannel_logout(
            request, request.path_params["provider"]
        )

    base = service.prefix
    routes = [
        Route(f"{base}/{{provider}}/login", login, methods=["GET"]),
        Route(f"{base}/{{provider}}/callback", callback, methods=["GET"]),
        Route(f"{base}/{{provider}}/link", link, methods=["POST"]),
        Route(f"{base}/{{provider}}/unlink", unlink, methods=["POST"]),
    ]
    if auth.logout_jti_model is not None:
        routes.append(
            Route(
                f"{base}/{{provider}}/backchannel-logout",
                backchannel_logout,
                methods=["POST"],
            )
        )
    return routes


__all__ = [
    "oauth_routes",
]

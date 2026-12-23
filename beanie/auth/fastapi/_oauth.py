"""
The routes of the login with a provider for FastAPI. All the checks are in
`beanie.auth.oauth._service` and `beanie.auth.oauth._handlers`, this only turns
them into a FastAPI router.

    GET  {prefix}/{provider}/login     the redirect to the provider
    GET  {prefix}/{provider}/callback  where the provider sends the person back
    POST {prefix}/{provider}/link      link another account (signed in, the
                                       password again): answers {"url": ...}
    POST {prefix}/{provider}/unlink    remove a linked account (signed in)
    POST {prefix}/{provider}/backchannel-logout
                                       the provider ends a session (only with
                                       `Auth(social=SocialSettings(logout_jti_model=...))`)
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from beanie.auth._result import AuthResult
from beanie.auth.fastapi._router import set_session_cookies
from beanie.auth.oauth._handlers import LinkBody, OAuthHandlers
from beanie.auth.oauth._service import COOKIE_NAME, TTL, OAuthService

if TYPE_CHECKING:
    from datetime import timedelta

    from beanie.auth.fastapi._adapter import FastAPIAuth

_LINK_BODY_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": False,
        "content": {
            "application/json": {"schema": LinkBody.model_json_schema()}
        },
    }
}


def build_oauth_router(
    fa: "FastAPIAuth[Any]",
    *,
    base_url: str,
    prefix: str,
    error_url: str,
    policies: Iterable[str],
    ttl: "timedelta" = TTL,
    cookie_name: str = COOKIE_NAME,
) -> APIRouter:
    auth = fa.auth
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
        cookie_secure=fa.cookie_secure,
        set_session_cookies=lambda response, issued, policy: (
            set_session_cookies(fa, response, issued, policy)
        ),
    )
    router = APIRouter(prefix=service.prefix, tags=["oauth"])
    maybe_principal = fa.current_principal(optional=True)

    @router.get("/{provider}/login")
    async def login(
        provider: str,
        request: Request,
        next: str | None = None,
        policy: str = "web",
    ) -> Response:
        return await handlers.login(
            request, provider, policy=policy, next_url=next
        )

    @router.get("/{provider}/callback")
    async def callback(
        provider: str,
        request: Request,
        principal: Annotated[AuthResult[Any] | None, Depends(maybe_principal)],
    ) -> Response:
        return await handlers.callback(request, provider, principal=principal)

    if auth.logout_jti_model is not None:

        @router.post("/{provider}/backchannel-logout")
        async def backchannel_logout(
            provider: str, request: Request
        ) -> Response:
            return await handlers.backchannel_logout(request, provider)

    @router.post("/{provider}/link", openapi_extra=_LINK_BODY_OPENAPI)
    async def link(
        provider: str,
        request: Request,
        principal: Annotated[AuthResult[Any] | None, Depends(maybe_principal)],
        next: str | None = None,
    ) -> Response:
        return await handlers.link(
            request, provider, principal=principal, next_url=next
        )

    @router.post(
        "/{provider}/unlink",
        status_code=204,
        openapi_extra=_LINK_BODY_OPENAPI,
    )
    async def unlink(
        provider: str,
        request: Request,
        principal: Annotated[AuthResult[Any] | None, Depends(maybe_principal)],
    ) -> Response:
        return await handlers.unlink(request, provider, principal=principal)

    return router

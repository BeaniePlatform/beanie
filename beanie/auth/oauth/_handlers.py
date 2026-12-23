"""
The handlers of the login with a provider, for every web adapter.

This single class turns the checks of `beanie.auth.oauth._service` into HTTP
for both Starlette and FastAPI on the shared Starlette `Request` and
`Response` types. An adapter only finds the provider, the policy and the
signed-in principal in its own way, calls a handler and returns what it
answers.

Domain refusals (`UnknownProviderError`, `UnknownPolicyError`,
`UnauthenticatedError`, `NotAllowedError`, `ReauthenticationRequiredError`,
`TooManyAttemptsError`, `LastSignInMethodError`, `AccountNotLinkedError`)
propagate to the class handlers registered by `add_beanie_error_handlers`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, ValidationError
from starlette.responses import RedirectResponse, Response

from beanie.auth._address import client_address
from beanie.auth._backends import challenge
from beanie.auth._tokens import SESSION, Issued, Session
from beanie.auth._web import NO_CACHE, token_body
from beanie.auth.oauth._codes import ACCESS_DENIED, OAUTH_STATUS
from beanie.auth.oauth._rights import may_manage_links
from beanie.auth.oauth._service import OAuthService
from beanie.auth.oauth._web import (
    backchannel_answer,
    failure_location,
    link_conflict_uses_json,
)
from beanie.exceptions import (
    AccountNotLinkedError,
    IdentityConflictError,
    NotAllowedError,
    OAuthError,
    OAuthSetupError,
    UnauthenticatedError,
    UnknownPolicyError,
)
from beanie.exceptions._error_code import code_of

if TYPE_CHECKING:
    from starlette.requests import Request

    from beanie.auth._core import Auth
    from beanie.auth._result import AuthResult

log = logging.getLogger("beanie.auth.oauth")

MAX_LINK_BODY = 2048  # bytes of the body of a link or unlink request

SessionCookies = Callable[[Response, Issued, Session], None]


class LinkBody(BaseModel):
    """The body of `POST .../link` and `POST .../unlink`: optional password confirmation."""

    password: str | None = Field(default=None, max_length=1024)


def json_response(
    content: dict[str, Any],
    status_code: int,
    headers: dict[str, str] | None = None,
) -> Response:
    """A JSON answer that no cache keeps."""
    return Response(
        content=json.dumps(content),
        status_code=status_code,
        media_type="application/json",
        headers={**NO_CACHE, **(headers or {})},
    )


def refusal(
    status_code: int, text: str, headers: dict[str, str] | None = None
) -> Response:
    """An answer of the web layer: `{"detail": text}`."""
    return json_response({"detail": text}, status_code, headers)


class OAuthHandlers:
    """
    The handlers of the OAuth routes. `set_session_cookies` is how the adapter
    puts the session and CSRF cookies on the answer of a good web login;
    `cookie_secure` is the flag of the cookie of the flow.
    """

    def __init__(
        self,
        auth: Auth[Any],
        service: OAuthService,
        *,
        error_url: str,
        policies: Iterable[str],
        cookie_secure: bool,
        set_session_cookies: SessionCookies,
    ) -> None:
        self.auth = auth
        self.service = service
        self.error_url = error_url
        self.cookie_secure = cookie_secure
        self.set_session_cookies = set_session_cookies
        self.allowed = tuple(policies)
        for name in self.allowed:
            if name not in auth.policies:
                known = ", ".join(auth.policies)
                raise OAuthSetupError(
                    f"the Auth has no policy {name!r}, it has: {known}",
                    hint="Name only policies of Auth(policies=...) in policies=.",
                )
        self.flow_path = service.prefix or "/"
        self.cookie_name = service.cookie_name

    # -- the cookie of the flow ------------------------------------------------

    def set_flow_cookie(
        self, response: Response, value: str, max_age: int
    ) -> None:
        response.set_cookie(
            self.cookie_name,
            value,
            max_age=max_age,
            path=self.flow_path,
            secure=self.cookie_secure,
            httponly=True,
            samesite="lax",  # the return from the provider is a GET navigation
        )

    def drop_flow_cookie(self, response: Response) -> None:
        response.delete_cookie(
            self.cookie_name,
            path=self.flow_path,
            secure=self.cookie_secure,
            httponly=True,
            samesite="lax",
        )

    # -- the answers of a failed login -----------------------------------------

    def failure_page(self, code: str) -> Response:
        response = RedirectResponse(
            failure_location(self.error_url, code), status_code=303
        )
        response.headers.update(NO_CACHE)
        self.drop_flow_cookie(response)
        return response

    def failure_json(self, code: str) -> Response:
        response = json_response({"error": code}, OAUTH_STATUS[code])
        self.drop_flow_cookie(response)
        return response

    # -- who may change linked accounts ----------------------------------------

    async def manager_of_links(self, principal: AuthResult[Any] | None) -> Any:
        """Return the user who may change linked accounts, or raise a refusal."""
        if principal is None:
            raise UnauthenticatedError(challenge(self.auth.backends))
        # a session may; a token only with the named right
        if not await may_manage_links(self.auth, principal):
            raise NotAllowedError()
        return principal.user

    async def confirm_link_change(
        self,
        request: Request,
        provider: str,
        principal: AuthResult[Any] | None,
    ) -> tuple[Any, Response | None]:
        user = await self.manager_of_links(principal)
        body = await read_link_body(request)
        if isinstance(body, Response):
            return None, body
        self.service.provider(provider)
        await self.auth.confirm_presence(
            user, body.password, principal=principal
        )
        return user, None

    # -- the routes ------------------------------------------------------------

    async def login(
        self,
        request: Request,
        provider: str,
        *,
        policy: str = "web",
        next_url: str | None = None,
    ) -> Response:
        if policy not in self.allowed:
            raise UnknownPolicyError()
        try:
            begun = await self.service.begin(
                provider, next_url=next_url, policy=policy
            )
        except OAuthError as error:
            log.warning("login with %s did not start: %s", provider, error)
            return self.failure_page(code_of(error))
        response = RedirectResponse(begun.url, status_code=303)
        response.headers.update(NO_CACHE)
        self.set_flow_cookie(response, begun.cookie, begun.max_age)
        return response

    async def callback(
        self,
        request: Request,
        provider: str,
        *,
        principal: AuthResult[Any] | None,
    ) -> Response:
        auth = self.auth
        cookie = request.cookies.get(self.cookie_name)
        chosen = self.service.policy_of(provider, cookie)
        bearer = chosen is not None and not isinstance(
            auth.policies.get(chosen), Session
        )
        failed = self.failure_json if bearer else self.failure_page
        link_user = principal.user if principal is not None else None
        try:
            done = await self.service.finish(
                provider,
                dict(request.query_params),
                cookie,
                link_user=link_user,
                user_agent=request.headers.get("user-agent"),
                address=client_address(request),
            )
        except OAuthError as error:
            log.warning("login with %s failed: %s", provider, error)
            return failed(code_of(error))
        except IdentityConflictError as error:
            # link mode: the account belongs to another user
            log.warning("linking %s failed: %s", provider, error)
            if not link_conflict_uses_json(bearer, principal):
                return self.failure_page(ACCESS_DENIED)
            response = json_response({"error": ACCESS_DENIED}, 409)
            self.drop_flow_cookie(response)
            return response
        issued = done.issued
        if issued is not None and bearer:
            response = json_response(token_body(issued, auth=auth), 200)
        else:
            response = RedirectResponse(done.next_url, status_code=303)
            response.headers.update(NO_CACHE)
            policy = auth.policies.get(done.policy)
            if (
                issued is not None
                and issued.kind == SESSION
                and isinstance(policy, Session)
            ):
                self.set_session_cookies(response, issued, policy)
        self.drop_flow_cookie(response)
        return response

    async def link(
        self,
        request: Request,
        provider: str,
        *,
        principal: AuthResult[Any] | None,
        next_url: str | None = None,
    ) -> Response:
        user, refused = await self.confirm_link_change(
            request, provider, principal
        )
        if refused is not None:
            return refused
        try:
            begun = await self.service.begin(
                provider, next_url=next_url, link_user=user
            )
        except OAuthError as error:
            log.warning("linking %s did not start: %s", provider, error)
            return self.failure_json(code_of(error))
        response = json_response({"url": begun.url}, 200)
        self.set_flow_cookie(response, begun.cookie, begun.max_age)
        return response

    async def unlink(
        self,
        request: Request,
        provider: str,
        *,
        principal: AuthResult[Any] | None,
    ) -> Response:
        user, refused = await self.confirm_link_change(
            request, provider, principal
        )
        if refused is not None:
            return refused
        # the last way to sign in cannot be removed: LastSignInMethodError,
        # which the handler of its class answers with a 409
        removed = await self.service.unlink(provider, user)
        if not removed:
            raise AccountNotLinkedError()
        return Response(status_code=204)

    async def backchannel_logout(
        self, request: Request, provider: str
    ) -> Response:
        # the provider calls this, not a browser: no cookie, no CSRF token
        status, content = await backchannel_answer(
            self.service, provider, await request.body()
        )
        return json_response(content, status)


async def read_link_body(request: Request) -> LinkBody | Response:
    """Read the JSON body of a link or unlink request, or return a 413/422 response.

    No value of the body is repeated in the answer.
    """
    raw = await request.body()
    if len(raw) > MAX_LINK_BODY:
        return refusal(413, "the body is too large")
    if raw.strip() in (b"", b"null"):
        return LinkBody()
    try:
        return LinkBody.model_validate_json(raw)
    except ValidationError as error:
        problems = [
            {"loc": list(found["loc"]), "msg": found["msg"]}
            for found in error.errors(include_input=False, include_url=False)
        ]
        return json_response({"detail": problems}, 422)

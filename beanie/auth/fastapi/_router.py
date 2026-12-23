from collections.abc import Sequence
from contextlib import suppress
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from beanie.auth._address import client_address
from beanie.auth._core import _services
from beanie.auth._core._sessions import _LoginSecondFactorRequiredError
from beanie.auth._identifiers import MAX_RAW
from beanie.auth._tokens import (
    SESSION,
    Issued,
    LoginRefused,
    RefreshRetry,
    Session,
)
from beanie.auth._web import (
    NO_CACHE,
    clear_browser_session_cookies,
    set_browser_session_cookies,
    token_body,
)
from beanie.auth.fastapi._adapter import browser_settings_of
from beanie.exceptions import (
    BadCredentialsError,
    BadSecondStepError,
    IdentifierTakenError,
    NoSecondStepError,
    TokenReusedError,
    UnknownPolicyError,
)

if TYPE_CHECKING:
    from beanie.auth.fastapi._adapter import FastAPIAuth


# the strategies whose credential the built-in logout may end:
# what Beanie manages: sessions, opaque tokens and JWTs of its own
_LOGOUT_METHODS = frozenset({"session", "api", "access", "jwt"})


class LoginBody(BaseModel):
    # the longest e-mail address, so the name is bounded before it is folded
    identifier: str = Field(max_length=MAX_RAW)
    password: str


class MfaBody(BaseModel):
    pending: str = Field(max_length=2048)
    code: str = Field(max_length=64)


class RefreshBody(BaseModel):
    refresh_token: str


class RegisterBody(BaseModel):
    identifiers: dict[str, Annotated[str, Field(max_length=MAX_RAW)]] = Field(
        min_length=1
    )
    password: str


# What every user shows. A field of your own model is shown only when it is
# named in `FastAPIAuth(public_fields=...)`: a list of what to hide would let
# any new secret field out.
PUBLIC_FIELDS = (
    "id",
    "is_active",
    "roles",
    "created_at",
    "last_login",
)


def public(user: Any, extra: Sequence[str] = ()) -> dict[str, Any]:
    """A user as the client sees it: the public fields and those you name."""
    shown = {*PUBLIC_FIELDS, *extra} - {"password_hash"}
    return user.model_dump(mode="json", include=shown)


def set_session_cookies(
    fa: "FastAPIAuth[Any]", response: Response, issued: Issued, policy: Session
) -> None:
    set_browser_session_cookies(
        response,
        settings=browser_settings_of(fa),
        cookie_name=fa.auth.cookie_name,
        issued=issued,
        policy=policy,
    )


def clear_session_cookies(fa: "FastAPIAuth[Any]", response: Response) -> None:
    clear_browser_session_cookies(
        response,
        settings=browser_settings_of(fa),
        cookie_name=fa.auth.cookie_name,
    )


def build_router(
    fa: "FastAPIAuth[Any]",
    *,
    register: bool,
    policies: Sequence[str] | None,
) -> APIRouter:
    auth = fa.auth
    router = APIRouter(tags=["auth"])
    current_user = fa.current_user()

    def set_cookies(
        response: Response, issued: Issued, policy: Session
    ) -> None:
        set_session_cookies(fa, response, issued, policy)

    def clear_cookies(response: Response) -> None:
        clear_session_cookies(fa, response)

    def answer(issued: Issued, chosen: Any) -> Response:
        if issued.kind == SESSION and isinstance(chosen, Session):
            response = Response(status_code=204)
            set_cookies(response, issued, chosen)
            return response
        return _json(token_body(issued, auth=auth))

    def password_refusal() -> BadCredentialsError:
        return BadCredentialsError(fa.challenge())

    @router.post("/login", status_code=200)
    async def login(
        body: LoginBody, request: Request, policy: str = "web"
    ) -> Response:
        chosen = auth.policies.get(policy)
        if chosen is None or (policies is not None and policy not in policies):
            raise UnknownPolicyError()
        address = client_address(request)
        user = await auth.authenticate(
            body.identifier, body.password, address=address
        )
        if user is None:
            raise password_refusal()
        try:
            issued = await auth.login(
                user,
                policy=policy,
                user_agent=request.headers.get("user-agent"),
                address=address,
            )
        except _LoginSecondFactorRequiredError as error:
            if error._from_on_login:
                raise
            # not 401 (that asks for WWW-Authenticate) and not 200 (a client
            # takes it for a success): the first step is done, the second is
            # at /login/mfa (R-5)
            return _json(
                {"error": "mfa_required", "pending": error.pending},
                status_code=403,
            )
        if isinstance(issued, LoginRefused):
            raise password_refusal()
        return answer(issued, chosen)

    @router.post("/login/mfa", status_code=200)
    async def login_mfa(body: MfaBody, request: Request) -> Response:
        gate = _services.second_factor(auth)
        if gate is None:
            raise NoSecondStepError()
        address = client_address(request)
        # the lock of the wrong codes is TooManyAttemptsError, the same answer
        # as the first step (the handler of the class gives it)
        done = await gate.finish(body.pending, body.code, address=address)
        refused = BadSecondStepError(fa.challenge())
        if done is None:
            raise refused
        user, policy, proof = done
        chosen = auth.policies.get(policy)
        if chosen is None or (policies is not None and policy not in policies):
            raise refused
        try:
            issued = await auth.login(
                user,
                policy=policy,
                user_agent=request.headers.get("user-agent"),
                address=address,
                second_factor=proof,
            )
        except _LoginSecondFactorRequiredError as error:
            if error._from_on_login:
                raise
            raise refused from error
        if isinstance(issued, LoginRefused):
            raise refused
        return answer(issued, chosen)

    @router.post("/refresh")
    async def refresh(body: RefreshBody, request: Request) -> Response:
        try:
            issued = await auth.refresh(
                body.refresh_token,
                user_agent=request.headers.get("user-agent"),
                address=client_address(request),
            )
        except TokenReusedError:
            issued = None
        if isinstance(issued, RefreshRetry):
            # a valid token, a slow storage: not an invalid grant (RFC 9110
            # 15.6.4); the same token works again
            return _json({"error": "temporarily_unavailable"}, status_code=503)
        if issued is None:
            return _json({"error": "invalid_grant"}, status_code=400)
        return _json(token_body(issued, auth=auth))

    @router.post("/logout", status_code=204)
    async def logout(request: Request) -> Response:
        # a refused key, Basic password or bearer token, a limit, an
        # unavailable provider and a CSRF refusal answer here:
        # nothing is ended and no cookie is cleared. A stale browser cookie
        # identifies as None and has no live session to end: logout is 204
        # and clears it. No credential, or a good one, is 204 too.
        principal = await fa._identify(request)
        found = fa.identified_of(request)
        if principal is not None and found is not None:
            # only the credential that identify accepted, and only what Beanie
            # manages (sessions, opaque tokens, JWTs of its own): a Basic
            # password or an external credential belongs to its own system
            sent = found.credential
            if sent is not None and principal.method in _LOGOUT_METHODS:
                await auth.logout(sent.value)
        response = Response(status_code=204)
        clear_cookies(response)
        return response

    @router.get("/me")
    async def me(
        user: Annotated[Any, Depends(current_user)],
    ) -> dict[str, Any]:
        return public(user, fa.public_fields)

    if register:

        @router.post("/register", status_code=202)
        async def register_user(
            body: RegisterBody, request: Request
        ) -> Response:
            # The answer does not reveal whether registration created an
            # account. The limit counts every try.
            address = client_address(request)
            key = f"register:{address or ''}"
            await auth.attempts_reserve(key, address)
            await _services.after_wrong_attempt(auth, address)
            # Keep the ordinary received response for a taken identifier.
            # Auth.register has already done the single password preparation.
            with suppress(IdentifierTakenError):
                await auth.register(
                    identifiers=body.identifiers, password=body.password
                )
            return _json({"status": "received"}, status_code=202)

    return router


def _json(content: dict[str, Any], status_code: int = 200) -> Response:
    import json

    return Response(
        content=json.dumps(content),
        status_code=status_code,
        media_type="application/json",
        headers=NO_CACHE,
    )

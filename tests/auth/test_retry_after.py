"""HTTP 429 Retry-After responses across FastAPI and Starlette auth endpoints."""

from collections.abc import Callable
from typing import Annotated

import httpx2
import pytest
from fastapi import Depends, FastAPI
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from beanie.auth import (
    Auth,
    AuthResult,
    Backend,
    BasicStrategy,
    BasicTransport,
    Credential,
    Identified,
    MFARealm,
    RequestInfo,
    Secrets,
    SocialSettings,
    TokenSettings,
    User,
)
from beanie.auth._mfa import MFA
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import OIDC
from beanie.auth.starlette import StarletteBackend, on_error, requires
from beanie.auth.starlette.oauth import oauth_routes
from beanie.exceptions import TooManyAttemptsError
from beanie.fastapi import add_beanie_error_handlers

pytestmark = pytest.mark.feature


class RetryAfterMember(User):
    pass


class RefusingAuth(Auth[RetryAfterMember]):
    def __init__(self, wait: float | None) -> None:
        super().__init__(
            user_model=RetryAfterMember,
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())]
            ),
            secrets=Secrets(b"a" * 32),
            mfa=MFARealm.required(),
            social=SocialSettings(
                authenticators=[
                    OIDC(
                        "test",
                        discovery_url="https://idp.example.test/.well-known/openid-configuration",
                        client_id="fixture",
                        client_secret="fixture",
                    )
                ]
            ),
        )
        self.wait = wait

    async def authenticate(
        self,
        identifier: str,
        password: str,
        *,
        address: str | None = None,
    ) -> RetryAfterMember | None:
        if self.wait is not None:
            raise TooManyAttemptsError(self.wait)
        return None

    async def identify(
        self, request: RequestInfo
    ) -> Identified[RetryAfterMember]:
        if request.header("x-fixture-session") == "signed-in":
            return Identified(
                AuthResult(
                    user=RetryAfterMember.model_construct(), method="session"
                ),
                None,
                Credential(value="signed-in", transport="header"),
                None,
            )
        return await super().identify(request)

    async def confirm_presence(
        self,
        user: RetryAfterMember,
        password: str | None = None,
        *,
        principal: AuthResult[RetryAfterMember] | None = None,
    ) -> None:
        raise TooManyAttemptsError(1.25)

    async def attempts_wait(self, key: str, address: str | None) -> float:
        return 1.25

    async def attempts_reserve(self, key: str, address: str | None) -> None:
        raise TooManyAttemptsError(1.25)


class RefusingMFA(MFA[RetryAfterMember]):
    async def finish(
        self, pending: str, code: str, *, address: str | None = None
    ) -> tuple[RetryAfterMember, str, str] | None:
        raise TooManyAttemptsError(1.25)


def fastapi_app(auth: Auth[RetryAfterMember]) -> FastAPI:
    app = FastAPI()
    add_beanie_error_handlers(app)
    adapter = FastAPIAuth(auth)
    current_user = adapter.current_user()
    app.include_router(adapter.router(register=True))
    app.include_router(adapter.oauth_router(base_url="https://test"))

    @app.get("/")
    async def home(
        user: Annotated[RetryAfterMember, Depends(current_user)],
    ) -> Response:
        return Response(status_code=204)

    return app


def starlette_app(auth: Auth[RetryAfterMember]) -> Starlette:
    @requires("home:read")
    def home(request: Request) -> Response:
        return Response(status_code=204)

    app = Starlette(
        routes=[
            Route("/", home),
            *oauth_routes(auth, base_url="https://test"),
        ],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    return app


@pytest.mark.parametrize("make_app", [fastapi_app, starlette_app])
@pytest.mark.parametrize("wait, expected", [(1.25, "2"), (0.25, "1")])
async def test_basic_throttle_refusal_returns_retry_after(
    make_app: Callable[[Auth[RetryAfterMember]], Starlette],
    wait: float,
    expected: str,
) -> None:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=make_app(RefusingAuth(wait)), raise_app_exceptions=False
        ),
        base_url="https://test",
    ) as client:
        response = await client.get("/", auth=("account", "fixture password"))
    assert response.status_code == 429
    assert response.headers["Retry-After"] == expected
    assert "too many attempts" in response.text
    assert "WWW-Authenticate" not in response.headers


@pytest.mark.parametrize("make_app", [fastapi_app, starlette_app])
async def test_basic_credential_refusal_returns_challenge(
    make_app: Callable[[Auth[RetryAfterMember]], Starlette],
) -> None:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=make_app(RefusingAuth(None))),
        base_url="https://test",
    ) as client:
        response = await client.get("/", auth=("account", "fixture password"))
    assert response.status_code == 401
    assert "Basic" in response.headers["WWW-Authenticate"]
    assert "Retry-After" not in response.headers


async def test_fastapi_login_uses_retry_after_convention() -> None:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=fastapi_app(RefusingAuth(1.25))),
        base_url="https://test",
    ) as client:
        response = await client.post(
            "/login",
            json={"identifier": "account", "password": "fixture password"},
        )
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "2"
    assert response.json() == {
        "detail": {
            "message": "too many attempts, try again in 2 seconds",
            "hint": "Wait 2 seconds, then try again.",
            "code": "too_many_attempts",
        }
    }


@pytest.mark.parametrize(
    "path, body",
    [
        ("/login/mfa", {"pending": "fixture", "code": "fixture"}),
        (
            "/register",
            {"identifiers": {"username": "account"}, "password": "fixture"},
        ),
    ],
)
async def test_fastapi_other_attempt_limits_keep_retry_after(
    path: str, body: dict[str, object]
) -> None:
    auth = RefusingAuth(1.25)
    RefusingMFA(auth, issuer="Fixture")
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=fastapi_app(auth)),
        base_url="https://test",
    ) as client:
        response = await client.post(path, json=body)
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "2"
    assert response.json() == {
        "detail": {
            "message": "too many attempts, try again in 2 seconds",
            "hint": "Wait 2 seconds, then try again.",
            "code": "too_many_attempts",
        }
    }


@pytest.mark.parametrize("make_app", [fastapi_app, starlette_app])
async def test_link_presence_refusal_keeps_retry_after(
    make_app: Callable[[Auth[RetryAfterMember]], Starlette],
) -> None:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=make_app(RefusingAuth(1.25))),
        base_url="https://test",
    ) as client:
        response = await client.post(
            "/oauth/test/link",
            json={"password": "fixture"},
            headers={"X-Fixture-Session": "signed-in"},
        )
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "2"
    assert "too many attempts" in response.text

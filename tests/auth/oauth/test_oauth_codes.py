"""OAuthError code propagation on refused login and link start in FastAPI and Starlette."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware

from beanie.auth import (
    Auth,
    Identifier,
    Identifiers,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import OIDC, AuthorizationRequest
from beanie.auth.starlette import StarletteBackend
from beanie.auth.starlette.oauth import oauth_routes
from beanie.exceptions import OAuthError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.feature

BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40

STATUS = {
    "cancelled": 400,
    "session_expired": 400,
    "provider_error": 502,
    "access_denied": 403,
}


class CodeUser(User):
    pass


class CodeIdentifier(Identifier):
    pass


class CodeToken(Token):
    pass


class CodeSocial(SocialAccount):
    pass


class RefusingOIDC(OIDC):
    """Real OIDC provider that can refuse start() with a chosen OAuthError code."""

    refuse: str | None = None

    async def start(self, callback_url: str) -> AuthorizationRequest:
        if self.refuse is not None:
            raise OAuthError(self.refuse, "the test says so")
        return await super().start(callback_url)


@pytest.fixture
async def oidc_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path) as pair:
        yield pair


@pytest.fixture
def idp(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return oidc_server[0]


@pytest.fixture
def refusing(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> RefusingOIDC:
    server, transport = oidc_server
    return RefusingOIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )


def build_auth(provider: RefusingOIDC) -> Auth[CodeUser]:
    return Auth(
        user_model=CodeUser,
        identifier_model=CodeIdentifier,
        token_model=CodeToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=MovableClock(),
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        social=SocialSettings(
            social_model=CodeSocial,
            authenticators=[provider],
            link_policy=LinkPolicy(create=True, link_by_email=True),
        ),
        mfa=MFARealm.disabled(),
    )


def make_app(side: str, auth: Auth[CodeUser]) -> Any:
    if side == "fastapi":
        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(FastAPIAuth(auth).oauth_router(base_url=BASE_URL))
        return app
    app = Starlette(
        routes=oauth_routes(auth, base_url=BASE_URL),
        middleware=[
            Middleware(
                AuthenticationMiddleware, backend=StarletteBackend(auth)
            )
        ],
    )
    add_beanie_error_handlers(app)
    return app


def client_for(app: Any) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        follow_redirects=False,
    )


async def sign_in(
    client: httpx2.AsyncClient, idp: LocalOIDC, **claims: Any
) -> None:
    response = await client.get("/oauth/fake/login")
    query = parse_qs(urlparse(response.headers["location"]).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        **claims,
    )
    done = await client.get(
        "/oauth/fake/callback",
        params={"code": code, "state": query["state"][0]},
    )
    assert done.status_code == 303, done.text


@pytest.mark.parametrize("code", sorted(STATUS))
@pytest.mark.parametrize("side", ["fastapi", "starlette"])
async def test_a_login_that_cannot_start_goes_to_the_error_page_with_its_code(
    refusing: RefusingOIDC, side: str, code: str
) -> None:
    async with init(CodeUser, CodeIdentifier, CodeToken, CodeSocial):
        auth = build_auth(refusing)
        refusing.refuse = code
        async with client_for(make_app(side, auth)) as client:
            response = await client.get("/oauth/fake/login")
    assert response.status_code == 303
    assert response.headers["location"] == f"/?error={code}"


@pytest.mark.parametrize("code", sorted(STATUS))
@pytest.mark.parametrize("side", ["fastapi", "starlette"])
async def test_a_link_that_cannot_start_answers_json_with_its_code(
    refusing: RefusingOIDC, idp: LocalOIDC, side: str, code: str
) -> None:
    async with init(CodeUser, CodeIdentifier, CodeToken, CodeSocial):
        auth = build_auth(refusing)
        async with client_for(make_app(side, auth)) as client:
            await sign_in(client, idp, sub="u-1")
            refusing.refuse = code
            csrf = client.cookies.get("beanie_csrf", "")
            response = await client.post(
                "/oauth/fake/link", headers={"X-CSRF-Token": csrf}
            )
    assert response.status_code == STATUS[code]
    assert response.json() == {"error": code}

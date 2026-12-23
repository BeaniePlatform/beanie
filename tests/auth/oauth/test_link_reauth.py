"""Linking a provider account requires password confirmation or a recent login across FastAPI and Starlette."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx2
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware

from beanie.auth import (
    AccessRefresh,
    Auth,
    Authority,
    AuthResult,
    Backend,
    Bearer,
    BearerTransport,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    PasswordHasher,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.csrf import csrf_token
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import OIDC
from beanie.auth.starlette import StarletteBackend, on_error
from beanie.auth.starlette.oauth import oauth_routes
from beanie.exceptions import ReauthenticationRequiredError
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
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40
PASSWORD = "a long password"

REAUTH_REQUIRED = {
    "detail": {
        "message": "the password is needed again",
        "hint": "Send the password again, or sign in again if you have none.",
        "code": "reauthentication_required",
    }
}


class ReauthMember(User):
    pass


class ReauthIdentifier(Identifier):
    pass


class ReauthToken(Token):
    pass


class ReauthSocial(SocialAccount):
    pass


@pytest.fixture
async def oidc_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path) as pair:
        yield pair


@pytest.fixture
def provider(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> OIDC:
    server, routing = oidc_server
    return OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
    )


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


def build_auth(
    provider: Any,
    clock: MovableClock,
    *,
    tokens: TokenSettings | None = None,
    rights: RightsSettings | None = None,
) -> Auth[ReauthMember]:
    kwargs: dict[str, Any] = {
        "user_model": ReauthMember,
        "identifier_model": ReauthIdentifier,
        "token_model": ReauthToken,
        "hasher": PasswordHasher(scrypt_n=2**12),
        "identifiers": [Identifiers.email()],
        "clock": clock,
        "social": SocialSettings(
            social_model=ReauthSocial, authenticators=[provider]
        ),
        "secrets": Secrets(current=SECRET),
        "tokens": tokens or TokenSettings(policies={"web": Session()}),
    }
    if rights is not None:
        kwargs["rights"] = rights
    kwargs.setdefault("mfa", MFARealm.disabled())
    return Auth(**kwargs)


def fastapi_app(auth: Auth[ReauthMember]) -> FastAPI:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix="/auth")
    app.include_router(fa.oauth_router(base_url=BASE_URL))
    return app


def starlette_app(auth: Auth[ReauthMember]) -> Starlette:
    app = Starlette(
        routes=oauth_routes(auth, base_url=BASE_URL),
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


@pytest.fixture(params=["fastapi", "starlette"])
def make_app(
    request: pytest.FixtureRequest,
) -> Callable[[Auth[ReauthMember]], FastAPI | Starlette]:
    return fastapi_app if request.param == "fastapi" else starlette_app


def client_for(app: FastAPI | Starlette) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        follow_redirects=False,
    )


async def sign_in_with_password(
    auth: Auth[ReauthMember], client: httpx2.AsyncClient
) -> tuple[ReauthMember, dict[str, str]]:
    ann = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    client.cookies.set("beanie_session", issued.token)
    return ann, {"X-CSRF-Token": csrf_token(issued.token)}


async def sign_in_without_password(
    auth: Auth[ReauthMember], client: httpx2.AsyncClient
) -> tuple[ReauthMember, dict[str, str]]:
    ann = await auth.register(identifiers={"email": "ann@example.com"})
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    client.cookies.set("beanie_session", issued.token)
    return ann, {"X-CSRF-Token": csrf_token(issued.token)}


async def test_link_endpoint_rejects_get_with_405(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            await sign_in_with_password(auth, client)
            response = await client.get("/oauth/fake/link")
        assert response.status_code == 405


async def test_user_with_password_confirms_it_and_gets_authorize_url(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            _, headers = await sign_in_with_password(auth, client)
            response = await client.post(
                "/oauth/fake/link",
                json={"password": PASSWORD},
                headers=headers,
            )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        url = urlparse(response.json()["url"])
        assert f"{url.scheme}://{url.netloc}{url.path}" == (
            "https://idp.example.test/authorize"
        )
        assert "beanie_oauth" in response.headers["set-cookie"]


@pytest.mark.parametrize(
    "body", [None, {}, {"password": ""}, {"password": "not it"}]
)
async def test_missing_or_wrong_password_refuses_link_with_403(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
    body: dict[str, str] | None,
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            _, headers = await sign_in_with_password(auth, client)
            response = await client.post(
                "/oauth/fake/link", json=body, headers=headers
            )
        assert response.status_code == 403
        assert response.json() == REAUTH_REQUIRED
        assert "set-cookie" not in response.headers


async def test_wrong_passwords_are_throttled_and_return_429(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            _, headers = await sign_in_with_password(auth, client)
            codes = [
                (
                    await client.post(
                        "/oauth/fake/link",
                        json={"password": "nope"},
                        headers=headers,
                    )
                ).status_code
                for _ in range(12)
            ]
            right = await client.post(
                "/oauth/fake/link",
                json={"password": PASSWORD},
                headers=headers,
            )
        assert codes[0] == 403
        assert 429 in codes
        assert right.status_code == 429
        assert int(right.headers["retry-after"]) >= 1
        detail = right.json()["detail"]
        assert detail["code"] == "too_many_attempts"
        assert "too many attempts" in detail["message"]
        assert detail["hint"].startswith("Wait ")


async def test_passwordless_user_needs_recent_login_within_ten_minutes(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            _, headers = await sign_in_without_password(auth, client)
            fresh = await client.post("/oauth/fake/link", headers=headers)
            clock.advance(minutes=11)
            old = await client.post("/oauth/fake/link", headers=headers)
        assert fresh.status_code == 200
        assert old.status_code == 403
        assert old.json() == REAUTH_REQUIRED


async def test_passwordless_old_session_is_refused_even_after_recent_login_elsewhere(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(provider, clock)
        ann = await auth.register(identifiers={"email": "ann@example.com"})
        old_session = await auth.login(ann, policy="web")
        assert isinstance(old_session, Issued)

        clock.advance(minutes=15)

        fresh_session = await auth.login(ann, policy="web")
        assert isinstance(fresh_session, Issued)

        app = make_app(auth)
        async with client_for(app) as old_client:
            old_client.cookies.set("beanie_session", old_session.token)
            old_headers = {"X-CSRF-Token": csrf_token(old_session.token)}
            link_from_old = await old_client.post(
                "/oauth/fake/link", headers=old_headers
            )
            unlink_from_old = await old_client.post(
                "/oauth/fake/unlink", headers=old_headers
            )

        async with client_for(app) as fresh_client:
            fresh_client.cookies.set("beanie_session", fresh_session.token)
            fresh_headers = {"X-CSRF-Token": csrf_token(fresh_session.token)}
            link_from_fresh = await fresh_client.post(
                "/oauth/fake/link", headers=fresh_headers
            )

        assert link_from_old.status_code == 403
        assert link_from_old.json() == REAUTH_REQUIRED
        assert unlink_from_old.status_code == 403
        assert unlink_from_old.json() == REAUTH_REQUIRED
        assert link_from_fresh.status_code == 200


async def test_bearer_token_with_link_right_still_requires_password(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(
            provider,
            clock,
            tokens=TokenSettings(policies={"web": Session(), "api": Bearer()}),
            rights=RightsSettings(
                roles=[Role(name="linker", rights={Authority.LINK_ACCOUNTS})]
            ),
        )
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await ann.set({ReauthMember.roles: ["linker"]})
        issued = await auth.login(ann, policy="api")
        assert isinstance(issued, Issued)
        headers = {"authorization": f"Bearer {issued.token}"}
        async with client_for(make_app(auth)) as client:
            asked = await client.post("/oauth/fake/link", headers=headers)
            given = await client.post(
                "/oauth/fake/link",
                json={"password": PASSWORD},
                headers=headers,
            )
        assert asked.status_code == 403
        assert asked.json() == REAUTH_REQUIRED
        assert given.status_code == 200


async def test_confirm_presence_refuses_wrong_or_missing_password(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(provider, clock)
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await auth.confirm_presence(ann, PASSWORD)
        for bad_password in ("wrong", None):
            with pytest.raises(ReauthenticationRequiredError) as caught:
                await auth.confirm_presence(ann, bad_password)
            assert caught.value.beanie_code == "reauthentication_required"
            assert "password" in str(caught.value).lower()
            assert (
                caught.value.public_hint == REAUTH_REQUIRED["detail"]["hint"]
            )


async def test_passwordless_jwt_step_up_checks_jwt_iat_and_rejects_stale_or_invalid_iat(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ReauthMember]], FastAPI | Starlette],
) -> None:
    async with init(ReauthMember, ReauthIdentifier, ReauthToken, ReauthSocial):
        auth = build_auth(
            provider,
            clock,
            tokens=TokenSettings(
                policies={
                    "web": Session(),
                    "mobile": AccessRefresh(access_format="jwt"),
                },
                jwt=JWTConfig(
                    secret=b"s" * 32,
                    issuer="https://app.example.test",
                    audience="api",
                ),
                backends=[Backend(BearerTransport(), JWTStrategy())],
            ),
            rights=RightsSettings(
                roles=[Role(name="linker", rights={Authority.LINK_ACCOUNTS})]
            ),
        )
        ann = await auth.register(identifiers={"email": "ann@example.com"})
        await ann.set({ReauthMember.roles: ["linker"]})
        jwt_pair = await auth.login(ann, policy="mobile")
        assert isinstance(jwt_pair, Issued)
        jwt_headers = {"authorization": f"Bearer {jwt_pair.token}"}

        app = make_app(auth)
        async with client_for(app) as client:
            fresh = await client.post("/oauth/fake/link", headers=jwt_headers)
        assert fresh.status_code == 200

        # Advance past RECENT_LOGIN (10 min), while still within access_ttl (15 min)
        clock.advance(minutes=11)
        # Refresh user.last_login via a separate session login
        other_session = await auth.login(ann, policy="web")
        assert isinstance(other_session, Issued)

        async with client_for(app) as client:
            stale = await client.post("/oauth/fake/link", headers=jwt_headers)
        assert stale.status_code == 403
        assert stale.json() == REAUTH_REQUIRED

        # Non-token / missing-iat / bool-iat credentials are refused fail-closed
        for bad_token in (None, {}, {"iat": True}, {"iat": "not-a-number"}):
            bad_principal: AuthResult[ReauthMember] = AuthResult(
                user=ann, token=bad_token, method="jwt"
            )
            with pytest.raises(ReauthenticationRequiredError) as caught:
                await auth.confirm_presence(ann, None, principal=bad_principal)
            assert caught.value.beanie_code == "reauthentication_required"
            assert "sign in again" in caught.value.beanie_hint.lower()

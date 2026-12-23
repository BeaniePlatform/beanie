"""Unlinking a provider account requires password confirmation or a recent login across FastAPI and Starlette."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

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
    Issued,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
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
PASSWORD = "a long password for ann"

REAUTH_REQUIRED = {
    "detail": {
        "message": "the password is needed again",
        "hint": "Send the password again, or sign in again if you have none.",
        "code": "reauthentication_required",
    }
}


class UnlinkMember(User):
    pass


class UnlinkIdentifier(Identifier):
    pass


class UnlinkToken(Token):
    pass


class UnlinkSocial(SocialAccount):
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
    server, transport = oidc_server
    return OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


def build_auth(provider: OIDC, clock: MovableClock) -> Auth[UnlinkMember]:
    return Auth(
        user_model=UnlinkMember,
        identifier_model=UnlinkIdentifier,
        token_model=UnlinkToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        social=SocialSettings(
            social_model=UnlinkSocial,
            authenticators=[provider],
        ),
        mfa=MFARealm.disabled(),
    )


def fastapi_app(auth: Auth[UnlinkMember]) -> FastAPI:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix="/auth")
    app.include_router(fa.oauth_router(base_url=BASE_URL))
    return app


def starlette_app(auth: Auth[UnlinkMember]) -> Starlette:
    app = Starlette(
        routes=[*oauth_routes(auth, base_url=BASE_URL)],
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
def app_of(
    request: pytest.FixtureRequest,
) -> Callable[[Auth[UnlinkMember]], FastAPI | Starlette]:
    return fastapi_app if request.param == "fastapi" else starlette_app


async def person(
    auth: Auth[UnlinkMember], *, password: str | None = PASSWORD
) -> tuple[UnlinkMember, str]:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=password
    )
    await auth.link_account(
        user, ProviderIdentity(provider="fake", subject="f-1")
    )
    await auth.link_account(
        user, ProviderIdentity(provider="github", subject="gh-1")
    )
    issued = await auth.login(user, policy="web")
    assert isinstance(issued, Issued)
    return user, issued.token


async def passwordless_person(
    auth: Auth[UnlinkMember],
) -> tuple[UnlinkMember, str]:
    user = await auth.register(identifiers={"email": "bob@example.com"})
    await auth.link_account(
        user, ProviderIdentity(provider="fake", subject="f-2")
    )
    await auth.link_account(
        user, ProviderIdentity(provider="github", subject="gh-2")
    )
    issued = await auth.login(user, policy="web")
    assert isinstance(issued, Issued)
    return user, issued.token


async def post_unlink(
    app: FastAPI | Starlette,
    token: str,
    provider_name: str = "fake",
    **body: Any,
) -> httpx2.Response:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        follow_redirects=False,
    ) as client:
        client.cookies.set("beanie_session", token)
        return await client.post(
            f"/oauth/{provider_name}/unlink",
            json=body or None,
            headers={"X-CSRF-Token": csrf_token(token)},
        )


async def linked_providers(
    auth: Auth[UnlinkMember], user: UnlinkMember
) -> list[str]:
    return sorted(a.provider for a in await auth.social_accounts(user))


async def test_a_borrowed_session_cannot_unlink_without_the_password(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user, token = await person(auth)
        response = await post_unlink(app_of(auth), token)
        assert response.status_code == 403
        assert response.json() == REAUTH_REQUIRED
        assert await linked_providers(auth, user) == ["fake", "github"]


async def test_a_wrong_password_does_not_unlink(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user, token = await person(auth)
        response = await post_unlink(
            app_of(auth), token, password="not the password"
        )
        assert response.status_code == 403
        assert response.json() == REAUTH_REQUIRED
        assert await linked_providers(auth, user) == ["fake", "github"]


async def test_the_right_password_unlinks(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user, token = await person(auth)
        response = await post_unlink(app_of(auth), token, password=PASSWORD)
        assert response.status_code == 204
        assert await linked_providers(auth, user) == ["github"]


async def test_wrong_passwords_are_counted_like_wrong_logins(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user, token = await person(auth)
        app = app_of(auth)
        codes = [
            (await post_unlink(app, token, password=f"wrong {n}")).status_code
            for n in range(30)
        ]
        assert 429 in codes
        assert set(codes) <= {403, 429}
        response = await post_unlink(app, token, password=PASSWORD)
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) >= 1
        assert await linked_providers(auth, user) == ["fake", "github"]


async def test_a_person_with_no_password_needs_a_login_of_the_last_ten_minutes(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user, token = await passwordless_person(auth)
        fresh = await post_unlink(app_of(auth), token)
        assert fresh.status_code == 204
        assert await linked_providers(auth, user) == ["github"]


async def test_a_person_with_no_password_and_an_old_login_is_refused(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user, token = await passwordless_person(auth)
        clock.now += timedelta(minutes=11)
        response = await post_unlink(app_of(auth), token)
        assert response.status_code == 403
        assert response.json() == REAUTH_REQUIRED
        assert await linked_providers(auth, user) == ["fake", "github"]


async def test_an_unknown_provider_is_404_before_any_confirmation(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        _, token = await person(auth)
        response = await post_unlink(
            app_of(auth), token, provider_name="nowhere"
        )
        assert response.status_code == 404


async def test_the_state_of_the_links_is_not_told_before_the_confirmation(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user = await auth.register(
            identifiers={"email": "cy@example.com"}, password=PASSWORD
        )
        issued = await auth.login(user, policy="web")
        assert isinstance(issued, Issued)
        app = app_of(auth)
        refused = await post_unlink(app, issued.token)
        assert refused.status_code == 403
        assert refused.json() == REAUTH_REQUIRED
        confirmed = await post_unlink(app, issued.token, password=PASSWORD)
        assert confirmed.status_code == 404


async def test_the_last_way_in_is_still_refused_after_the_confirmation(
    app_of: Callable[[Auth[UnlinkMember]], FastAPI | Starlette],
    provider: OIDC,
    clock: MovableClock,
) -> None:
    async with init(UnlinkMember, UnlinkIdentifier, UnlinkToken, UnlinkSocial):
        auth = build_auth(provider, clock)
        user = await auth.register(identifiers={"email": "di@example.com"})
        await auth.link_account(
            user, ProviderIdentity(provider="fake", subject="f-3")
        )
        issued = await auth.login(user, policy="web")
        assert isinstance(issued, Issued)
        response = await post_unlink(app_of(auth), issued.token)
        assert response.status_code == 409
        assert await linked_providers(auth, user) == ["fake"]

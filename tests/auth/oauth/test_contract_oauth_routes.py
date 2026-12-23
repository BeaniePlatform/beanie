"""Contract tests for FastAPI and Starlette OAuth routes: refusals, start failures, return-path limits, and CSRF off."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware

from beanie._rights import Right
from beanie.auth import (
    Auth,
    Bearer,
    BrowserSettings,
    Identifier,
    Identifiers,
    Issued,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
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
from beanie.auth.oauth import OIDC, GitHub
from beanie.auth.starlette import StarletteBackend, on_error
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

pytestmark = pytest.mark.contract

BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40
PASSWORD = "a long enough password"
LONG_RETURN_PATH = "/search?q=" + "q" * 1700


class ContractMember(User):
    pass


class ContractIdentifier(Identifier):
    pass


class ContractToken(Token):
    pass


class ContractSocial(SocialAccount):
    pass


class BrokenProvider:
    """A provider whose login cannot start because discovery failed."""

    name = "broken"
    redirect = True
    logout = False

    async def start(self, redirect_uri: str) -> Any:
        raise OAuthError("provider_error", "the discovery document is down")

    async def identify(self, proof: Any) -> Any:
        raise AssertionError("never called")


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
    providers: list[Any], clock: MovableClock
) -> Auth[ContractMember]:
    return Auth(
        user_model=ContractMember,
        identifier_model=ContractIdentifier,
        token_model=ContractToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        social=SocialSettings(
            social_model=ContractSocial,
            authenticators=providers,
            link_policy=LinkPolicy(create=True, link_by_email=True),
        ),
        clock=clock,
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session(), "api": Bearer()}),
        rights=RightsSettings(
            roles=[Role(name="reader", rights={Right.READ})]
        ),
        mfa=MFARealm.disabled(),
    )


def fastapi_app(auth: Auth[ContractMember]) -> FastAPI:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix="/auth")
    app.include_router(fa.oauth_router(base_url=BASE_URL))
    return app


def starlette_app(auth: Auth[ContractMember], **router: Any) -> Starlette:
    app = Starlette(
        routes=oauth_routes(auth, base_url=BASE_URL, **router),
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
) -> Callable[[Auth[ContractMember]], FastAPI | Starlette]:
    return fastapi_app if request.param == "fastapi" else starlette_app


def client_for(app: FastAPI | Starlette) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        follow_redirects=False,
    )


async def sign_in(
    auth: Auth[ContractMember], client: httpx2.AsyncClient
) -> tuple[ContractMember, Issued]:
    ann = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    client.cookies.set("beanie_session", issued.token)
    return ann, issued


def assert_refusal(
    response: httpx2.Response, status: int, code: str, message: str
) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"detail"}
    assert set(body["detail"]) == {"message", "hint", "code"}
    assert body["detail"]["code"] == code
    assert body["detail"]["message"] == message
    assert body["detail"]["hint"]


def flow_cookie_dropped(response: httpx2.Response) -> bool:
    cookies = [
        c.lower()
        for c in response.headers.get_list("set-cookie")
        if c.startswith("beanie_oauth=")
    ]
    return bool(cookies) and "max-age=0" in cookies[0]


# -- uniform class-based refusals across FastAPI and Starlette ---------------


async def test_unknown_provider_at_login_is_404_class_refusal(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        async with client_for(make_app(auth)) as client:
            response = await client.get("/oauth/nowhere/login")
        assert_refusal(response, 404, "unknown_provider", "unknown provider")


async def test_unknown_policy_at_login_is_400_class_refusal(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        async with client_for(make_app(auth)) as client:
            response = await client.get("/oauth/fake/login?policy=nope")
        assert_refusal(response, 400, "unknown_policy", "unknown policy")


async def test_linking_and_unlinking_unknown_provider_are_404_class_refusals(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        async with client_for(make_app(auth)) as client:
            _, issued = await sign_in(auth, client)
            headers = {"X-CSRF-Token": csrf_token(issued.token)}
            link_resp = await client.post(
                "/oauth/nowhere/link", headers=headers
            )
            unlink_resp = await client.post(
                "/oauth/nowhere/unlink", headers=headers
            )
        assert_refusal(link_resp, 404, "unknown_provider", "unknown provider")
        assert_refusal(
            unlink_resp, 404, "unknown_provider", "unknown provider"
        )


async def test_unlinking_unlinked_account_is_404_class_refusal(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        async with client_for(make_app(auth)) as client:
            _, issued = await sign_in(auth, client)
            response = await client.post(
                "/oauth/fake/unlink",
                json={"password": PASSWORD},
                headers={"X-CSRF-Token": csrf_token(issued.token)},
            )
        assert_refusal(
            response, 404, "account_not_linked", "this account is not linked"
        )


async def test_token_without_link_right_is_403_class_refusal(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        ann = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["reader"],
        )
        issued = await auth.login(ann, policy="api")
        assert isinstance(issued, Issued)
        headers = {"authorization": f"Bearer {issued.token}"}
        async with client_for(make_app(auth)) as client:
            link = await client.post("/oauth/fake/link", headers=headers)
            unlink = await client.post("/oauth/fake/unlink", headers=headers)
        assert_refusal(link, 403, "not_allowed", "not allowed")
        assert_refusal(unlink, 403, "not_allowed", "not allowed")


async def test_unauthenticated_link_is_401_class_refusal_with_challenge(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        async with client_for(make_app(auth)) as client:
            response = await client.post("/oauth/fake/link")
        assert_refusal(response, 401, "unauthenticated", "Not authenticated")
        assert response.headers["www-authenticate"]


async def test_too_many_wrong_passwords_at_link_return_429_with_retry_after(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        async with client_for(make_app(auth)) as client:
            _, issued = await sign_in(auth, client)
            headers = {"X-CSRF-Token": csrf_token(issued.token)}
            wrong = {"password": "wrong"}
            response = await client.post(
                "/oauth/fake/link", json=wrong, headers=headers
            )
            for _ in range(30):
                if response.status_code == 429:
                    break
                response = await client.post(
                    "/oauth/fake/link", json=wrong, headers=headers
                )
        assert response.status_code == 429
        assert int(response.headers["retry-after"]) > 0
        detail = response.json()["detail"]
        assert detail["code"] == "too_many_attempts"
        assert "too many attempts" in detail["message"]
        assert detail["hint"].startswith("Wait ")


async def test_invalid_provider_email_creates_user_without_identifier(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        identity = ProviderIdentity(
            provider="fake",
            subject="u-bad-mail",
            email="not an address",
            email_verified=True,
        )
        user = await auth.resolve_identity(identity)
        assert user is not None
        assert await ContractIdentifier.find_all().count() == 0


# -- provider start failures, overlong return path, and csrf disabled --------


async def test_login_that_cannot_start_redirects_to_error_page_and_drops_cookie(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider, BrokenProvider()], clock)
        async with client_for(make_app(auth)) as client:
            response = await client.get("/oauth/broken/login")
        assert response.status_code == 303
        assert response.headers["location"] == "/?error=provider_error"
        assert response.headers["cache-control"] == "no-store"
        assert flow_cookie_dropped(response)


async def test_link_that_cannot_start_returns_502_provider_error(
    provider: OIDC,
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider, BrokenProvider()], clock)
        async with client_for(make_app(auth)) as client:
            _, issued = await sign_in(auth, client)
            response = await client.post(
                "/oauth/broken/link",
                json={"password": PASSWORD},
                headers={"X-CSRF-Token": csrf_token(issued.token)},
            )
        assert response.status_code == 502
        assert response.json() == {"error": "provider_error"}


@pytest.mark.parametrize("route", ["login", "link"])
async def test_routes_return_400_input_error_for_overlong_return_path(
    clock: MovableClock,
    make_app: Callable[[Auth[ContractMember]], FastAPI | Starlette],
    route: Literal["login", "link"],
) -> None:
    github = GitHub(
        client_id="local-client", client_secret="local-placeholder"
    )
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([github], clock)
        headers: dict[str, str] = {}
        method = "GET"
        async with client_for(make_app(auth)) as client:
            if route == "link":
                user = await auth.register(
                    identifiers={"email": "alex@example.test"}
                )
                issued = await auth.login(user, policy="web")
                assert isinstance(issued, Issued)
                client.cookies.set("beanie_session", issued.token)
                headers["X-CSRF-Token"] = csrf_token(issued.token)
                method = "POST"
            response = await client.request(
                method,
                f"/oauth/github/{route}",
                headers=headers,
                params={"next": LONG_RETURN_PATH},
            )
        assert response.status_code == 400
        assert "shorten" in response.text.lower()
        assert "return path" in response.text.lower()
        assert response.json()["detail"]["code"] == "oauth_return_path"
        assert "location" not in response.headers
        assert "set-cookie" not in response.headers


async def test_starlette_login_omits_csrf_cookie_when_csrf_disabled(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ContractMember, ContractIdentifier, ContractToken, ContractSocial
    ):
        auth = build_auth([provider], clock)
        app = starlette_app(auth, browser_settings=BrowserSettings(csrf=False))
        async with client_for(app) as client:
            response = await client.get("/oauth/fake/login")
            query = parse_qs(urlparse(response.headers["location"]).query)
            code = idp.authorize(
                redirect_uri=CALLBACK,
                nonce=query["nonce"][0],
                code_challenge=query["code_challenge"][0],
            )
            done = await client.get(
                "/oauth/fake/callback",
                params={"code": code, "state": query["state"][0]},
            )
        names = [c.split("=")[0] for c in done.headers.get_list("set-cookie")]
        assert "beanie_session" in names
        assert "beanie_csrf" not in names

"""FastAPI and Starlette OAuth adapters share one handler set and return identical answers."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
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
    AccessRefresh,
    Auth,
    Bearer,
    BrowserSettings,
    Identifier,
    Identifiers,
    Issued,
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
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40
ADAPTERS = ["fastapi", "starlette"]
HEADERS = ("cache-control", "retry-after", "www-authenticate", "location")
DROPPED = [
    "httponly=",
    "max-age=0",
    "path=/oauth",
    "samesite=lax",
    "secure=",
]


class ParityMember(User):
    pass


class ParityIdentifier(Identifier):
    pass


class ParityToken(Token):
    pass


class ParitySocial(SocialAccount):
    pass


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


def policies() -> dict[str, Any]:
    return {
        "web": Session(),
        "mobile": AccessRefresh(access_ttl=timedelta(minutes=15)),
        "api": Bearer(),
    }


def make_auth(
    provider: OIDC,
    clock: MovableClock,
) -> Auth[ParityMember]:
    return Auth(
        user_model=ParityMember,
        identifier_model=ParityIdentifier,
        token_model=ParityToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies=policies()),
        social=SocialSettings(
            authenticators=[provider],
            social_model=ParitySocial,
            link_policy=LinkPolicy(create=True, link_by_email=True),
        ),
        clock=clock,
        mfa=MFARealm.disabled(),
    )


def app_for(
    adapter: str,
    auth: Auth[ParityMember],
    *,
    browser_settings: BrowserSettings | None = None,
    **options: Any,
) -> FastAPI | Starlette:
    if adapter == "fastapi":
        app: FastAPI | Starlette = FastAPI()
        fastapi = FastAPIAuth(auth, browser_settings=browser_settings)
        app.include_router(fastapi.oauth_router(base_url=BASE_URL, **options))
    else:
        app = Starlette(
            routes=oauth_routes(
                auth,
                base_url=BASE_URL,
                browser_settings=browser_settings,
                **options,
            ),
            middleware=[
                Middleware(
                    AuthenticationMiddleware,
                    backend=StarletteBackend(
                        auth, browser_settings=browser_settings
                    ),
                    on_error=on_error,
                )
            ],
        )
    add_beanie_error_handlers(app)
    return app


def client_for(app: FastAPI | Starlette) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        follow_redirects=False,
    )


def bare(address: str) -> str:
    """Strip random query values (state, nonce) while preserving query keys."""
    parts = urlparse(address)
    if not parts.netloc:
        return address
    return (
        parts._replace(query="").geturl()
        + "?"
        + ",".join(sorted(parse_qs(parts.query)))
    )


def seen(response: httpx2.Response) -> dict[str, Any]:
    """Normalize an HTTP response into a comparable dict."""
    try:
        body: Any = response.json()
    except ValueError:
        body = response.text
    if isinstance(body, dict) and "url" in body:
        body = {**body, "url": bare(body["url"])}
    cookies: dict[str, list[str]] = {}
    for line in response.headers.get_list("set-cookie"):
        name, _, rest = line.partition("=")
        attributes = sorted(
            part.strip().lower().split("=")[0] + "=" + part.partition("=")[2]
            for part in rest.split(";")[1:]
            if "expires" not in part.lower()
        )
        cookies[name] = attributes
    return {
        "status": response.status_code,
        "body": body,
        "headers": {
            name: bare(response.headers[name])
            if name == "location"
            else response.headers[name]
            for name in HEADERS
            if name in response.headers
        },
        "cookies": cookies,
    }


async def answers(
    provider: OIDC,
    clock: MovableClock,
    make_request: Callable[[httpx2.AsyncClient], Awaitable[httpx2.Response]],
    *,
    browser_settings: BrowserSettings | None = None,
    **options: Any,
) -> dict[str, dict[str, Any]]:
    """Run the same request against both adapters with fresh databases."""
    found: dict[str, dict[str, Any]] = {}
    for adapter in ADAPTERS:
        async with init(
            ParityMember, ParityIdentifier, ParityToken, ParitySocial
        ):
            auth = make_auth(provider, clock)
            async with client_for(
                app_for(
                    adapter,
                    auth,
                    browser_settings=browser_settings,
                    **options,
                )
            ) as client:
                found[adapter] = seen(await make_request(client))
    return found


async def sign_in(
    client: httpx2.AsyncClient, idp: LocalOIDC, **claims: Any
) -> dict[str, str]:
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
    return {"X-CSRF-Token": client.cookies.get("beanie_csrf", "")}


async def begin_flow(
    client: httpx2.AsyncClient,
    idp: LocalOIDC,
    path: str = "/oauth/fake/login",
    **claims: Any,
) -> dict[str, str]:
    response = await client.get(path)
    query = parse_qs(urlparse(response.headers["location"]).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        **claims,
    )
    return {"code": code, "state": query["state"][0]}


ANONYMOUS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "login of an unknown provider": ("GET", "/oauth/nope/login", {}),
    "login with an unknown policy": ("GET", "/oauth/fake/login?policy=x", {}),
    "login with a policy that is not allowed": (
        "GET",
        "/oauth/fake/login?policy=mobile",
        {},
    ),
    "callback of an unknown provider": ("GET", "/oauth/nope/callback", {}),
    "callback without the flow cookie": (
        "GET",
        "/oauth/fake/callback?code=a&state=b",
        {},
    ),
    "callback with a provider error": (
        "GET",
        "/oauth/fake/callback?error=access_denied&state=b",
        {},
    ),
    "link without a session": ("POST", "/oauth/fake/link", {}),
    "unlink without a session": ("POST", "/oauth/fake/unlink", {}),
    "link of an unknown provider without a session": (
        "POST",
        "/oauth/nope/link",
        {},
    ),
}


@pytest.mark.parametrize("case", ANONYMOUS)
async def test_an_anonymous_request_gets_the_same_answer(
    case: str, provider: OIDC, clock: MovableClock
) -> None:
    method, path, extra = ANONYMOUS[case]

    async def send(client: httpx2.AsyncClient) -> httpx2.Response:
        return await client.request(method, path, **extra)

    found = await answers(provider, clock, send, policies=("web",))
    assert found["fastapi"] == found["starlette"]


async def test_the_flow_cookie_follows_browser_settings_in_both(
    provider: OIDC, clock: MovableClock
) -> None:
    settings = BrowserSettings(cookie_secure=False)

    async def send(client: httpx2.AsyncClient) -> httpx2.Response:
        return await client.get("/sign-in/fake/login")

    found = await answers(
        provider,
        clock,
        send,
        browser_settings=settings,
        prefix="/sign-in",
        ttl=timedelta(minutes=2),
    )
    assert found["fastapi"] == found["starlette"]
    cookie_attrs = found["fastapi"]["cookies"]["beanie_oauth"]
    assert "secure=" not in cookie_attrs
    assert "path=/sign-in" in cookie_attrs
    assert "max-age=120" in cookie_attrs


BODIES: dict[str, bytes] = {
    "an empty body": b"",
    "not json": b"{nope",
    "a list": b"[1, 2]",
    "a number password": b'{"password": 7}',
    "a very long password": json.dumps({"password": "p" * 1500}).encode(),
    "an oversized body": b"{" + b" " * 2048 + b"}",
}


@pytest.mark.parametrize("endpoint", ["link", "unlink"])
@pytest.mark.parametrize("case", BODIES)
async def test_signed_in_link_and_unlink_read_body_identically(
    endpoint: str,
    case: str,
    provider: OIDC,
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    async def send(client: httpx2.AsyncClient) -> httpx2.Response:
        headers = await sign_in(client, idp, sub="u-1")
        return await client.post(
            f"/oauth/fake/{endpoint}",
            content=BODIES[case],
            headers={**headers, "content-type": "application/json"},
        )

    found = await answers(provider, clock, send, policies=("web",))
    assert found["fastapi"] == found["starlette"]


SIGNED_IN: dict[str, str] = {
    "unlink of an unknown provider": "/oauth/nope/unlink",
    "unlink of the last way in": "/oauth/fake/unlink",
    "link of an unknown provider": "/oauth/nope/link",
}


@pytest.mark.parametrize("case", SIGNED_IN)
async def test_a_signed_in_person_gets_the_same_answer(
    case: str, provider: OIDC, clock: MovableClock, idp: LocalOIDC
) -> None:
    path = SIGNED_IN[case]

    async def send(client: httpx2.AsyncClient) -> httpx2.Response:
        headers = await sign_in(client, idp, sub="u-1")
        return await client.post(path, headers=headers)

    found = await answers(provider, clock, send, policies=("web",))
    assert found["fastapi"] == found["starlette"]


@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_every_answer_of_the_callback_drops_the_flow_cookie(
    adapter: str, provider: OIDC, clock: MovableClock, idp: LocalOIDC
) -> None:
    """Failed page, failed JSON, token JSON, browser conflict and API conflict all drop the flow cookie."""
    async with init(ParityMember, ParityIdentifier, ParityToken, ParitySocial):
        auth = make_auth(provider, clock)
        options = {"policies": ("web", "mobile")}
        async with client_for(app_for(adapter, auth, **options)) as bob:
            await sign_in(bob, idp, sub="u-1", email="bob@example.com")
        async with client_for(app_for(adapter, auth, **options)) as client:
            failed_page = await client.get(
                "/oauth/fake/callback", params={"error": "x", "state": "y"}
            )
            await client.get("/oauth/fake/login?policy=mobile")
            failed_json = await client.get(
                "/oauth/fake/callback", params={"error": "x", "state": "y"}
            )
            ok = await begin_flow(
                client,
                idp,
                "/oauth/fake/login?policy=mobile",
                sub="u-3",
                email="cara@example.com",
            )
            token = await client.get("/oauth/fake/callback", params=ok)
        async with client_for(app_for(adapter, auth, **options)) as ann:
            headers = await sign_in(
                ann, idp, sub="u-2", email="ann@example.com"
            )
            linking = await ann.post("/oauth/fake/link", headers=headers)
            assert linking.status_code == 200
            found_q = parse_qs(urlparse(linking.json()["url"]).query)
            browser_conflict = await ann.get(
                "/oauth/fake/callback",
                params={
                    "code": idp.authorize(
                        redirect_uri=CALLBACK,
                        nonce=found_q["nonce"][0],
                        code_challenge=found_q["code_challenge"][0],
                        sub="u-1",
                    ),
                    "state": found_q["state"][0],
                },
            )
        # API caller conflict returns 409 JSON and drops the flow cookie
        ann_social = await ParitySocial.find_one(ParitySocial.subject == "u-2")
        assert ann_social is not None
        ann_user = await ParityMember.find_one(
            ParityMember.id == ann_social.user_id
        )
        assert ann_user is not None
        api_issued = await auth.login(ann_user, policy="api")
        assert isinstance(api_issued, Issued)
        async with client_for(app_for(adapter, auth, **options)) as api_client:
            # Start link via session, finish with bearer caller for 409 JSON
            api_headers = await sign_in(
                api_client, idp, sub="u-2", email="ann@example.com"
            )
            linking2 = await api_client.post(
                "/oauth/fake/link", headers=api_headers
            )
            assert linking2.status_code == 200
            found_q2 = parse_qs(urlparse(linking2.json()["url"]).query)
            api_client.cookies.delete("beanie_session")
            api_conflict = await api_client.get(
                "/oauth/fake/callback",
                params={
                    "code": idp.authorize(
                        redirect_uri=CALLBACK,
                        nonce=found_q2["nonce"][0],
                        code_challenge=found_q2["code_challenge"][0],
                        sub="u-1",
                    ),
                    "state": found_q2["state"][0],
                },
                headers={"authorization": f"Bearer {api_issued.token}"},
            )
        assert failed_page.status_code == 303
        assert failed_json.status_code == 400
        assert token.status_code == 200
        assert browser_conflict.status_code == 303
        assert api_conflict.status_code == 409
        for response in (
            failed_page,
            failed_json,
            token,
            browser_conflict,
            api_conflict,
        ):
            assert seen(response)["cookies"]["beanie_oauth"] == DROPPED


@pytest.mark.parametrize("endpoint", ["link", "unlink"])
@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_link_and_unlink_body_limits_are_enforced(
    endpoint: str,
    adapter: str,
    provider: OIDC,
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    def padded(size: int) -> bytes:
        base = b'{"password": "p", "pad": ""}'
        return base.replace(b'""', b'"' + b"x" * (size - len(base)) + b'"')

    cases: dict[str, httpx2.Response] = {}
    for name, content in {
        "exactly 2048 bytes": padded(2048),
        "2049 bytes": padded(2049),
        "a null body": b"null",
        "1024 characters": json.dumps({"password": "p" * 1024}).encode(),
        "1025 characters": json.dumps({"password": "p" * 1025}).encode(),
        "a secret in a list": b'{"password": ["secret-value"]}',
    }.items():
        async with init(
            ParityMember, ParityIdentifier, ParityToken, ParitySocial
        ):
            auth = make_auth(provider, clock)
            async with client_for(app_for(adapter, auth)) as client:
                headers = await sign_in(client, idp, sub="u-1")
                cases[name] = await client.post(
                    f"/oauth/fake/{endpoint}",
                    content=content,
                    headers={**headers, "content-type": "application/json"},
                )
    assert len(padded(2048)) == 2048
    assert cases["2049 bytes"].status_code == 413
    assert cases["2049 bytes"].json() == {"detail": "the body is too large"}
    assert cases["exactly 2048 bytes"].status_code != 413
    assert cases["a null body"].status_code != 422
    assert cases["1024 characters"].status_code != 422
    assert cases["1025 characters"].status_code == 422
    refused = cases["a secret in a list"]
    assert refused.status_code == 422
    assert refused.json() == {
        "detail": [
            {"loc": ["password"], "msg": "Input should be a valid string"}
        ]
    }
    assert "secret-value" not in refused.text


@pytest.mark.parametrize("endpoint", ["link", "unlink"])
def test_fastapi_documents_link_and_unlink_body_in_openapi(
    endpoint: str, provider: OIDC, clock: MovableClock
) -> None:
    auth = make_auth(provider, clock)
    app = app_for("fastapi", auth)
    assert isinstance(app, FastAPI)
    schema = app.openapi()["paths"][f"/oauth/{{provider}}/{endpoint}"]["post"]
    body = schema["requestBody"]["content"]["application/json"]["schema"]
    password = body["properties"]["password"]
    assert {"type": "string", "maxLength": 1024} in password["anyOf"]

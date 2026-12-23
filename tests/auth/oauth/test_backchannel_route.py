"""Back-channel logout route, jti replay store TTL, sid tracking, and storage failure retry."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2
import pytest
from fastapi import FastAPI
from joserfc import jwt
from starlette.applications import Starlette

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
    UsedLogoutToken,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import OIDC, GitHub
from beanie.auth.starlette.oauth import oauth_routes
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import MovableClock
from tests.support.database import init, init_with_client_options
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.feature

EVENT = "http://schemas.openid.net/event/backchannel-logout"
BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
PATH = "/oauth/fake/backchannel-logout"
FORM = {"content-type": "application/x-www-form-urlencoded"}
SECRET = "k" * 40


class LogoutMember(User):
    pass


class LogoutIdentifier(Identifier):
    pass


class LogoutTokenRow(Token):
    pass


class LogoutSocial(SocialAccount):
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


def build_auth(
    providers: list[Any],
    clock: MovableClock,
    *,
    with_jti_store: bool = True,
) -> Auth[LogoutMember]:
    social_kwargs: dict[str, Any] = {
        "social_model": LogoutSocial,
        "authenticators": providers,
        "link_policy": LinkPolicy(create=True, link_by_email=True),
    }
    if with_jti_store:
        social_kwargs["logout_jti_model"] = UsedLogoutToken
    return Auth(
        user_model=LogoutMember,
        identifier_model=LogoutIdentifier,
        token_model=LogoutTokenRow,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        social=SocialSettings(**social_kwargs),
        mfa=MFARealm.disabled(),
    )


@pytest.fixture
async def auth(provider: OIDC) -> AsyncIterator[Auth[LogoutMember]]:
    clock = MovableClock()
    async with init(
        LogoutMember,
        LogoutIdentifier,
        LogoutTokenRow,
        LogoutSocial,
        UsedLogoutToken,
    ):
        yield build_auth([provider], clock)


def client_for(app: Any) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        follow_redirects=False,
    )


def fastapi_app(auth: Auth[LogoutMember]) -> FastAPI:
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(FastAPIAuth(auth).oauth_router(base_url=BASE_URL))
    return app


@pytest.fixture
async def client(
    auth: Auth[LogoutMember],
) -> AsyncIterator[httpx2.AsyncClient]:
    async with client_for(fastapi_app(auth)) as c:
        yield c


async def sign_in(
    client: httpx2.AsyncClient, idp: LocalOIDC, **extra: Any
) -> None:
    client.cookies.clear()
    response = await client.get("/oauth/fake/login")
    query = parse_qs(urlparse(response.headers["location"]).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        extra=extra,
    )
    done = await client.get(
        "/oauth/fake/callback",
        params={"code": code, "state": query["state"][0]},
    )
    assert done.status_code == 303, done.text


def logout_token(idp: LocalOIDC, **more: Any) -> str:
    now = int(time.time())
    body: dict[str, Any] = {
        "iss": ISSUER,
        "aud": idp.client_id,
        "iat": now,
        "exp": now + 120,
        "jti": "jti-1",
        "sub": "u-1",
        "sid": "sid-1",
        "events": {EVENT: {}},
    }
    body.update(more)
    body = {key: value for key, value in body.items() if value is not None}
    return jwt.encode({"alg": "RS256", "kid": idp.kid}, body, idp.key)


async def send(
    client: httpx2.AsyncClient, token: str, path: str = PATH
) -> httpx2.Response:
    return await client.post(
        path, content=urlencode({"logout_token": token}), headers=FORM
    )


async def live() -> list[LogoutTokenRow]:
    return await LogoutTokenRow.find({"revoked_at": None}).to_list()


# -- sid storage on login rows -------------------------------------------------


async def test_the_login_keeps_the_provider_and_its_sid_on_the_row(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    rows = await LogoutTokenRow.find_all().to_list()
    assert [(r.provider, r.provider_sid) for r in rows] == [("fake", "sid-1")]


async def test_a_login_without_a_sid_keeps_none(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp)
    rows = await LogoutTokenRow.find_all().to_list()
    assert [(r.provider, r.provider_sid) for r in rows] == [("fake", None)]


async def test_token_by_provider_sid_index_uses_provider_sid_field(
    client: httpx2.AsyncClient,
) -> None:
    indexes = await LogoutTokenRow.get_pymongo_collection().index_information()
    assert indexes["by_provider_sid"]["key"] == [
        ("provider", 1),
        ("provider_sid", 1),
    ]


# -- route behavior ------------------------------------------------------------


async def test_a_logout_token_with_a_sid_ends_that_session_only(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    await sign_in(client, idp, sid="sid-2")
    reply = await send(client, logout_token(idp))
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    assert [r.provider_sid for r in await live()] == ["sid-2"]


async def test_a_logout_token_with_only_a_sub_ends_every_session(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    await sign_in(client, idp, sid="sid-2")
    reply = await send(client, logout_token(idp, sid=None))
    assert reply.status_code == 200
    assert await live() == []


async def test_a_sid_of_no_session_ends_nothing_and_is_still_good(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    reply = await send(client, logout_token(idp, sid="sid-9"))
    assert reply.status_code == 200
    assert len(await live()) == 1


async def test_a_person_we_do_not_know_is_a_good_answer_and_ends_nothing(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    reply = await send(client, logout_token(idp, sub="nobody", sid=None))
    assert reply.status_code == 200
    assert len(await live()) == 1


async def test_a_session_of_another_provider_with_the_same_sid_stays(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    await LogoutTokenRow.find_all().update({"$set": {"provider": "other"}})
    reply = await send(client, logout_token(idp))
    assert reply.status_code == 200
    assert len(await live()) == 1


async def test_the_same_logout_token_works_once(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    token = logout_token(idp)
    assert (await send(client, token)).status_code == 200
    await sign_in(client, idp, sid="sid-1")
    again = await send(client, token)
    assert again.status_code == 400
    assert again.json() == {"error": "invalid_request"}
    assert len(await live()) == 1


async def test_a_logout_whose_revoke_failed_can_be_sent_again(
    provider: OIDC, idp: LocalOIDC
) -> None:
    """The logout jti is recorded only after sessions are revoked, so a retry after a DB failure succeeds."""
    clock = MovableClock()
    app_name = unique_app_name()
    async with init_with_client_options(
        LogoutMember,
        LogoutIdentifier,
        LogoutTokenRow,
        LogoutSocial,
        UsedLogoutToken,
        client_options={"appName": app_name},
    ) as db:
        local_auth = build_auth([provider], clock)
        async with client_for(fastapi_app(local_auth)) as local_client:
            await sign_in(local_client, idp, sid="sid-1")
            token = logout_token(idp)

            async with failpoint(
                db.client,
                mode={"times": 1},
                data={"failCommands": ["update"], "errorCode": 11600},
            ):
                failed = await send(local_client, token)
            assert failed.status_code == 500

            assert len(await live()) == 1
            assert await UsedLogoutToken.find_all().count() == 0

            again = await send(local_client, token)
            assert again.status_code == 200
            assert await live() == []
            assert await UsedLogoutToken.find_all().count() == 1


async def test_the_jti_row_has_a_time_to_live(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    await send(client, logout_token(idp))
    rows = await UsedLogoutToken.find_all().to_list()
    assert [r.jti for r in rows] == ["fake:jti-1"]
    collection = UsedLogoutToken.get_pymongo_collection()
    indexes = await collection.index_information()
    assert any(
        spec.get("expireAfterSeconds") == 0 for spec in indexes.values()
    )


async def test_a_wrong_token_is_refused_and_ends_nothing(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    reply = await send(client, logout_token(idp, nonce="n"))
    assert reply.status_code == 400
    assert reply.json() == {"error": "invalid_request"}
    assert reply.headers["cache-control"] == "no-store"
    assert len(await live()) == 1
    assert await UsedLogoutToken.find_all().to_list() == []


@pytest.mark.parametrize(
    "content",
    [b"", b"other=1", b"logout_token=", b"logout_token=a&logout_token=b"],
)
async def test_a_body_without_one_logout_token_is_refused(
    client: httpx2.AsyncClient, content: bytes
) -> None:
    reply = await client.post(PATH, content=content, headers=FORM)
    assert reply.status_code == 400
    assert reply.json() == {"error": "invalid_request"}


async def test_a_huge_body_is_refused(client: httpx2.AsyncClient) -> None:
    reply = await client.post(
        PATH, content=b"logout_token=" + b"a" * 100_000, headers=FORM
    )
    assert reply.status_code == 400


async def test_an_unknown_provider_is_404(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    reply = await send(
        client, logout_token(idp), "/oauth/nobody/backchannel-logout"
    )
    assert reply.status_code == 404


async def test_a_provider_without_back_channel_logout_is_404(
    idp: LocalOIDC,
) -> None:
    clock = MovableClock()
    github = GitHub(client_id="gh-client", client_secret="gh-secret")
    async with init(
        LogoutMember,
        LogoutIdentifier,
        LogoutTokenRow,
        LogoutSocial,
        UsedLogoutToken,
    ):
        gh_auth = build_auth([github], clock)
        async with client_for(fastapi_app(gh_auth)) as local_client:
            reply = await send(
                local_client,
                logout_token(idp),
                "/oauth/github/backchannel-logout",
            )
    assert reply.status_code == 404


async def test_a_sub_only_logout_leaves_the_sessions_of_no_provider(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    await LogoutTokenRow.find_all().update({"$set": {"provider": None}})
    reply = await send(client, logout_token(idp, sid=None))
    assert reply.status_code == 200
    assert len(await live()) == 1


async def test_without_the_store_the_route_does_not_exist(
    provider: OIDC, idp: LocalOIDC
) -> None:
    clock = MovableClock()
    async with init(
        LogoutMember, LogoutIdentifier, LogoutTokenRow, LogoutSocial
    ):
        no_store_auth = build_auth([provider], clock, with_jti_store=False)
        async with client_for(fastapi_app(no_store_auth)) as local_client:
            reply = await send(local_client, logout_token(idp))
    assert reply.status_code == 404


def test_the_store_is_a_model_for_init_beanie(
    auth: Auth[LogoutMember],
) -> None:
    assert UsedLogoutToken in auth.models


# -- Starlette adapter ---------------------------------------------------------


async def test_starlette_has_the_same_route(
    auth: Auth[LogoutMember], idp: LocalOIDC
) -> None:
    app = Starlette(routes=oauth_routes(auth, base_url=BASE_URL))
    add_beanie_error_handlers(app)
    async with client_for(app) as local_client:
        await sign_in(local_client, idp, sid="sid-1")
        reply = await send(local_client, logout_token(idp))
        assert reply.status_code == 200
        assert await live() == []
        again = await send(local_client, logout_token(idp))
        assert again.status_code == 400


# -- hostile expiry and malformed jwks_uri -------------------------------------


@pytest.mark.parametrize(
    "expires",
    [
        pytest.param(1e300, id="float-overflow"),
        pytest.param(10**18, id="far-future-int"),
        pytest.param(10**400, id="huge-int"),
        pytest.param("two-days-ahead", id="two-days-ahead"),
    ],
)
async def test_an_expiry_no_clock_can_hold_is_refused(
    client: httpx2.AsyncClient, idp: LocalOIDC, expires: Any
) -> None:
    exp = (
        int(time.time()) + 2 * 86_400
        if expires == "two-days-ahead"
        else expires
    )
    await sign_in(client, idp, sid="sid-1")
    reply = await send(client, logout_token(idp, exp=exp))
    assert reply.status_code == 400
    assert len(await live()) == 1
    assert await UsedLogoutToken.find_all().count() == 0


async def test_an_expiry_is_held_to_one_day_ahead(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    await sign_in(client, idp, sid="sid-1")
    day = 86_400
    beyond = await send(
        client, logout_token(idp, exp=int(time.time()) + day + 600)
    )
    assert beyond.status_code == 400
    assert len(await live()) == 1
    inside = await send(
        client, logout_token(idp, exp=int(time.time()) + day - 600)
    )
    assert inside.status_code == 200
    assert await live() == []


async def test_a_key_set_address_that_is_not_a_url_is_a_refusal(
    client: httpx2.AsyncClient, idp: LocalOIDC
) -> None:
    idp.jwks_uri = f"{ISSUER}/\x00jwks"
    reply = await send(client, logout_token(idp))
    assert reply.status_code == 400

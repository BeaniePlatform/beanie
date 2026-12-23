"""Public OAuthService begin/finish reference scenario against a real local TLS OIDC server."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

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
from beanie.auth.oauth import OIDC, Begun, OAuthService
from beanie.exceptions import OAuthError
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.scenario

BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40


class ReferenceUser(User):
    pass


class ReferenceIdentifier(Identifier):
    pass


class ReferenceToken(Token):
    pass


class ReferenceSocial(SocialAccount):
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
    provider: OIDC, *, link_policy: LinkPolicy | None = None
) -> Auth[ReferenceUser]:
    social_kwargs: dict[str, Any] = {
        "social_model": ReferenceSocial,
        "authenticators": [provider],
        "link_policy": link_policy
        if link_policy is not None
        else LinkPolicy(create=True, link_by_email=True),
    }
    return Auth(
        user_model=ReferenceUser,
        identifier_model=ReferenceIdentifier,
        token_model=ReferenceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=MovableClock(),
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        social=SocialSettings(**social_kwargs),
        mfa=MFARealm.disabled(),
    )


async def round_trip(
    service: OAuthService[ReferenceUser], idp: LocalOIDC, **claims: Any
) -> tuple[Begun, dict[str, str]]:
    begun = await service.begin("fake")
    query = parse_qs(urlparse(begun.url).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        **claims,
    )
    return begun, {"code": code, "state": query["state"][0]}


async def test_service_begin_and_finish_make_the_account_and_the_session(
    provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        ReferenceUser, ReferenceIdentifier, ReferenceToken, ReferenceSocial
    ):
        service = OAuthService(build_auth(provider), base_url=BASE_URL)
        assert service.callback_url("fake") == CALLBACK
        begun, query = await round_trip(service, idp)
        done = await service.finish("fake", query, begun.cookie)
        assert done.issued is not None
        assert done.issued.token.startswith("bns_")
        assert await ReferenceUser.count() == 1


async def test_a_used_code_does_not_work_a_second_time(
    provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        ReferenceUser, ReferenceIdentifier, ReferenceToken, ReferenceSocial
    ):
        service = OAuthService(build_auth(provider), base_url=BASE_URL)
        begun, query = await round_trip(service, idp)
        await service.finish("fake", query, begun.cookie)
        with pytest.raises(OAuthError) as caught:
            await service.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "provider_error"
        assert "invalid_grant" in str(caught.value)


async def test_a_link_policy_that_creates_nobody_gives_access_denied(
    provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        ReferenceUser, ReferenceIdentifier, ReferenceToken, ReferenceSocial
    ):
        auth = build_auth(provider, link_policy=LinkPolicy(create=False))
        service = OAuthService(auth, base_url=BASE_URL)
        begun, query = await round_trip(service, idp)
        with pytest.raises(OAuthError) as caught:
            await service.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "no user may log in with this identity" in str(caught.value)
        assert await ReferenceUser.count() == 0

"""Unit tests for the shared OAuthHandlers class and link body reader."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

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
from beanie.auth.oauth import OIDC
from beanie.auth.oauth._handlers import (
    LinkBody,
    OAuthHandlers,
    read_link_body,
)
from beanie.auth.oauth._service import OAuthService
from beanie.exceptions import OAuthSetupError
from tests.support.auth_providers import MovableClock
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.unit

BASE_URL = "https://app.example.test"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40


class HandlerMember(User):
    pass


class HandlerIdentifier(Identifier):
    pass


class HandlerToken(Token):
    pass


class HandlerSocial(SocialAccount):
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


def make_auth(provider: OIDC, clock: MovableClock) -> Auth[HandlerMember]:
    return Auth(
        user_model=HandlerMember,
        identifier_model=HandlerIdentifier,
        token_model=HandlerToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        social=SocialSettings(
            authenticators=[provider],
            social_model=HandlerSocial,
            link_policy=LinkPolicy(create=True, link_by_email=True),
        ),
        clock=clock,
        mfa=MFARealm.disabled(),
    )


def request_with_body(body: bytes) -> Request:
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        await asyncio.sleep(0)
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/oauth/fake/link",
        "headers": [(b"content-type", b"application/json")],
    }
    return Request(scope, receive)


def test_handlers_refuse_unknown_policy_with_hint(provider: OIDC) -> None:
    clock = MovableClock()
    auth = make_auth(provider, clock)
    service = OAuthService(auth, base_url=BASE_URL, prefix="/oauth")
    with pytest.raises(OAuthSetupError, match="no policy 'nope'") as raised:
        OAuthHandlers(
            auth,
            service,
            error_url="/",
            policies=("nope",),
            cookie_secure=True,
            set_session_cookies=lambda response, issued, policy: None,
        )
    assert raised.value.beanie_hint == (
        "Name only policies of Auth(policies=...) in policies=."
    )


@pytest.mark.parametrize("raw", [b"", b"   ", b"null", b" null "])
async def test_read_link_body_accepts_empty_and_null(raw: bytes) -> None:
    parsed = await read_link_body(request_with_body(raw))
    assert isinstance(parsed, LinkBody)
    assert parsed.password is None


async def test_read_link_body_enforces_size_limit_and_hides_input() -> None:
    over = await read_link_body(request_with_body(b"x" * 2049))
    assert not isinstance(over, LinkBody)
    assert over.status_code == 413
    assert json.loads(bytes(over.body)) == {"detail": "the body is too large"}
    assert over.headers["cache-control"] == "no-store"

    bad = await read_link_body(
        request_with_body(b'{"password": ["secret-leak"]}')
    )
    assert not isinstance(bad, LinkBody)
    assert bad.status_code == 422
    text = bytes(bad.body).decode()
    assert "secret-leak" not in text
    assert json.loads(text) == {
        "detail": [
            {"loc": ["password"], "msg": "Input should be a valid string"}
        ]
    }

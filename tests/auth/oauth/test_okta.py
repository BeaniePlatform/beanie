"""Okta OIDC preset against a real local TLS server and okta-jwt-verifier."""

from __future__ import annotations

import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from joserfc.jwk import RSAKey
from okta_jwt_verifier.request_executor import RequestExecutor

from beanie.auth.oauth import PROVIDER_ERROR, Okta
from beanie.exceptions import OAuthError, OAuthSetupError
from tests.support.oauth_providers import (
    LocalOIDC,
    LoopbackRoutingTransport,
    oidc_login,
    serve_oidc,
)

pytestmark = pytest.mark.unit

DOMAIN = "dev-1.okta.com"
ISSUER = f"https://{DOMAIN}"


@pytest.fixture
async def okta_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path, LocalOIDC(issuer=ISSUER)) as pair:
        yield pair


@pytest.fixture
def idp(
    okta_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return okta_server[0]


@pytest.fixture
def provider(
    okta_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> Any:
    server, transport = okta_server
    threads: list[int] = []

    class Keys(RequestExecutor):
        def fire_request_sync(self, uri: str, **params: Any) -> dict[str, Any]:
            threads.append(threading.get_ident())
            return {"keys": [server.key.as_dict(private=False)]}

    class LocalOkta(Okta):
        def _okta_executor(self) -> Any:
            return Keys

    found: Any = LocalOkta(
        domain=DOMAIN,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )
    found.threads = threads
    return found


def test_okta_has_its_name_and_discovery(provider: Okta) -> None:
    assert provider.name == "okta"
    assert provider.issuer == ISSUER
    assert (
        provider.discovery_url == f"{ISSUER}/.well-known/openid-configuration"
    )


@pytest.mark.parametrize("bad_domain", ["", "a/b", "a:443"])
def test_okta_refuses_invalid_domain_at_setup(bad_domain: str) -> None:
    with pytest.raises(OAuthSetupError, match="domain") as caught:
        Okta(domain=bad_domain, client_id="c", client_secret="s")
    assert caught.value.beanie_hint


async def test_a_person_signs_in(idp: LocalOIDC, provider: Okta) -> None:
    identity = await oidc_login(idp, provider)
    assert identity.provider == "okta"
    assert identity.subject == "u-1"


async def test_the_library_checks_the_token_in_a_thread(
    idp: LocalOIDC, provider: Any
) -> None:
    await oidc_login(idp, provider)
    assert provider.threads
    assert threading.get_ident() not in provider.threads


@pytest.mark.parametrize(
    "claims, reason",
    [
        ({"aud": "another-client"}, "aud"),
        ({"iss": "https://evil.example.test"}, "iss"),
        ({"exp": int(time.time()) - 3600}, "expired"),
    ],
    ids=["audience", "issuer", "expired"],
)
async def test_a_token_that_does_not_pass_a_check_is_refused(
    idp: LocalOIDC, provider: Okta, claims: dict[str, Any], reason: str
) -> None:
    idp.id_token_overrides = claims
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert reason in str(caught.value).lower()
    assert caught.value.beanie_hint


async def test_a_token_signed_with_another_key_is_refused(
    idp: LocalOIDC, provider: Okta
) -> None:
    idp.signing_key = RSAKey.generate_key(2048, {"kid": "key-1"})
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "signature" in str(caught.value).lower()
    assert caught.value.beanie_hint


async def test_a_token_without_a_nonce_is_refused(
    idp: LocalOIDC, provider: Okta
) -> None:
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider, with_nonce=False)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "nonce" in str(caught.value).lower()

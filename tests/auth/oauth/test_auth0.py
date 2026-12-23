"""Auth0 OIDC preset against a real local TLS server and auth0-python verifier."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from auth0.authentication.token_verifier import AsymmetricSignatureVerifier
from joserfc.jwk import RSAKey

from beanie.auth.oauth import PROVIDER_ERROR, Auth0
from beanie.exceptions import OAuthError, OAuthSetupError
from tests.support.oauth_providers import (
    LocalOIDC,
    LoopbackRoutingTransport,
    oidc_login,
    serve_oidc,
)

pytestmark = pytest.mark.unit

DOMAIN = "tenant.eu.auth0.com"
ISSUER = f"https://{DOMAIN}/"


@pytest.fixture
async def auth0_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path, LocalOIDC(issuer=ISSUER)) as pair:
        yield pair


@pytest.fixture
def idp(
    auth0_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return auth0_server[0]


@pytest.fixture
def provider(
    auth0_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> Auth0:
    server, transport = auth0_server

    class LocalAuth0(Auth0):
        def _signature_verifier(self, jwks_url: str) -> Any:
            verifier = AsymmetricSignatureVerifier(jwks_url)
            verifier._fetcher._cache_jwks(
                {"keys": [server.key.as_dict(private=False)]}
            )
            return verifier

    return LocalAuth0(
        domain=DOMAIN,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )


def test_auth0_has_its_name_and_issuer(provider: Auth0) -> None:
    assert provider.name == "auth0"
    assert provider.issuer == ISSUER
    assert provider.discovery_url == (
        f"https://{DOMAIN}/.well-known/openid-configuration"
    )


@pytest.mark.parametrize("bad_domain", ["", "a/b", "a:443"])
def test_auth0_refuses_invalid_domain_at_setup(bad_domain: str) -> None:
    with pytest.raises(OAuthSetupError, match="domain") as caught:
        Auth0(domain=bad_domain, client_id="c", client_secret="s")
    assert caught.value.beanie_hint


async def test_a_person_signs_in(idp: LocalOIDC, provider: Auth0) -> None:
    identity = await oidc_login(idp, provider)
    assert identity.provider == "auth0"
    assert identity.subject == "u-1"


@pytest.mark.parametrize(
    "claims, reason",
    [
        ({"aud": "another-client"}, "Audience"),
        ({"iss": "https://evil.example.test"}, "Issuer"),
        ({"exp": int(time.time()) - 3600}, "Expiration"),
    ],
    ids=["audience", "issuer", "expired"],
)
async def test_a_token_that_does_not_pass_a_check_is_refused(
    idp: LocalOIDC, provider: Auth0, claims: dict[str, Any], reason: str
) -> None:
    idp.id_token_overrides = claims
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert reason.lower() in str(caught.value).lower()
    assert caught.value.beanie_hint


async def test_a_token_signed_with_another_key_is_refused(
    idp: LocalOIDC, provider: Auth0
) -> None:
    idp.signing_key = RSAKey.generate_key(2048, {"kid": "key-1"})
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "signature" in str(caught.value).lower()
    assert caught.value.beanie_hint


async def test_a_token_without_a_nonce_is_refused(
    idp: LocalOIDC, provider: Auth0
) -> None:
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider, with_nonce=False)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "nonce" in str(caught.value).lower()
    assert caught.value.beanie_hint


@pytest.mark.parametrize("name", ["sub", "iat"])
async def test_a_token_without_sub_or_iat_is_refused(
    idp: LocalOIDC, provider: Auth0, name: str
) -> None:
    idp.drop_id_token_claims = (name,)
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert name in str(caught.value).lower()


async def test_a_token_with_a_sub_that_is_not_text_is_refused(
    idp: LocalOIDC, provider: Auth0
) -> None:
    idp.id_token_overrides = {"sub": None}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "sub" in str(caught.value).lower()
    assert caught.value.beanie_hint


async def test_a_token_issued_in_the_future_is_refused(
    idp: LocalOIDC, provider: Auth0
) -> None:
    idp.id_token_overrides = {"iat": int(time.time()) + 3600}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "future" in str(caught.value).lower()

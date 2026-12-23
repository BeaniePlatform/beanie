"""Keycloak OIDC preset against a real local TLS realm server."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from joserfc.jwk import RSAKey

from beanie.auth.oauth import PROVIDER_ERROR, Keycloak
from beanie.exceptions import OAuthError, OAuthSetupError
from tests.support.oauth_providers import (
    LocalOIDC,
    LoopbackRoutingTransport,
    oidc_login,
    serve_oidc,
)

pytestmark = pytest.mark.unit

URL = "https://sso.example.test"
REALM = "staff"
ISSUER = f"{URL}/realms/{REALM}"


@pytest.fixture
async def keycloak_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    idp = LocalOIDC(issuer=ISSUER, path_prefix=f"/realms/{REALM}")
    async with serve_oidc(tmp_path, idp) as pair:
        yield pair


@pytest.fixture
def idp(
    keycloak_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return keycloak_server[0]


@pytest.fixture
def provider(
    keycloak_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> Keycloak:
    server, transport = keycloak_server
    return Keycloak(
        url=URL,
        realm=REALM,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )


def test_keycloak_has_its_name_and_issuer(provider: Keycloak) -> None:
    assert provider.name == "keycloak"
    assert provider.issuer == ISSUER
    assert (
        provider.discovery_url == f"{ISSUER}/.well-known/openid-configuration"
    )


@pytest.mark.parametrize("bad_realm", ["", "a/b"])
def test_keycloak_refuses_invalid_realm_at_setup(bad_realm: str) -> None:
    with pytest.raises(OAuthSetupError, match="realm") as caught:
        Keycloak(url=URL, realm=bad_realm, client_id="c", client_secret="s")
    assert caught.value.beanie_hint


@pytest.mark.parametrize("bad_url", ["", "http://sso.example.test"])
def test_keycloak_refuses_non_https_url_at_setup(bad_url: str) -> None:
    with pytest.raises(OAuthSetupError, match="url") as caught:
        Keycloak(url=bad_url, realm=REALM, client_id="c", client_secret="s")
    assert caught.value.beanie_hint


async def test_a_person_signs_in(idp: LocalOIDC, provider: Keycloak) -> None:
    identity = await oidc_login(idp, provider)
    assert identity.provider == "keycloak"
    assert identity.subject == "u-1"


async def test_a_realm_of_another_name_is_not_this_issuer(
    idp: LocalOIDC, provider: Keycloak
) -> None:
    idp.id_token_overrides = {"iss": f"{URL}/realms/other"}
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "iss" in str(caught.value)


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
    idp: LocalOIDC, provider: Keycloak, claims: dict[str, Any], reason: str
) -> None:
    idp.id_token_overrides = claims
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert reason in str(caught.value).lower()


async def test_a_token_signed_with_another_key_is_refused(
    idp: LocalOIDC, provider: Keycloak
) -> None:
    idp.signing_key = RSAKey.generate_key(2048, {"kid": "key-1"})
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "signature" in str(caught.value).lower()


async def test_a_token_without_a_nonce_is_refused(
    idp: LocalOIDC, provider: Keycloak
) -> None:
    with pytest.raises(OAuthError) as caught:
        await oidc_login(idp, provider, with_nonce=False)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "nonce" in str(caught.value).lower()

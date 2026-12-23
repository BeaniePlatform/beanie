"""Microsoft Entra ID preset against a real local TLS server and msal."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from beanie.auth.oauth import ACCESS_DENIED, PROVIDER_ERROR, Entra, OAuthProof
from beanie.exceptions import InitError, OAuthError, OAuthSetupError
from tests.support.oauth_providers import (
    LocalRequest,
    LocalResponse,
    LoopbackRoutingTransport,
    serve_local_tls,
)

pytestmark = pytest.mark.unit

REDIRECT = "https://app.example.test/oauth/entra/callback"
LOGIN = "https://login.microsoftonline.com"
TENANT = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-8888-7777-6666-555555555555"
DOMAIN = "contoso.onmicrosoft.com"
KEY = RSAKey.generate_key(2048, {"kid": "entra-key"})
OTHER_KEY = RSAKey.generate_key(2048, {"kid": "entra-key"})


class _MsalAnswer:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self.text = json.dumps(body)
        self.content = self.text.encode()
        self.headers = {"Content-Type": "application/json"}
        self.reason = "answer"

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict[str, Any]:
        return json.loads(self.text)


class LocalEntraIdP:
    """Serves login.microsoftonline.com discovery/JWKS over TLS and msal HTTP."""

    client_id = "client-1"

    def __init__(self) -> None:
        self.id_token_claims: dict[str, Any] = {}
        self.signing_key = KEY
        self.token_error: str | None = None
        self.nonce = ""
        self.posts: list[dict[str, Any]] = []
        self.threads: list[int] = []

    def discovery(self, tenant: str) -> dict[str, Any]:
        if tenant in ("common", "organizations", "consumers"):
            issuer = f"{LOGIN}/{{tenantid}}/v2.0"
        elif tenant == DOMAIN:
            issuer = f"{LOGIN}/{TENANT}/v2.0"
        else:
            issuer = f"{LOGIN}/{tenant}/v2.0"
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{LOGIN}/{tenant}/oauth2/v2.0/authorize",
            "token_endpoint": f"{LOGIN}/{tenant}/oauth2/v2.0/token",
            "jwks_uri": f"{LOGIN}/{tenant}/discovery/v2.0/keys",
            "response_types_supported": ["code"],
            "subject_types_supported": ["pairwise"],
            "id_token_signing_alg_values_supported": ["RS256"],
        }

    def id_token(self) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": f"{LOGIN}/{TENANT}/v2.0",
            "sub": "u-1",
            "aud": self.client_id,
            "iat": now,
            "exp": now + 600,
            "nonce": self.nonce,
            "tid": TENANT,
            "oid": "o-1",
            "email": "ann@contoso.example",
            "name": "Ann",
        }
        claims.update(self.id_token_claims)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(
            {"alg": "RS256", "kid": "entra-key"}, claims, self.signing_key
        )

    def handle(self, request: LocalRequest) -> LocalResponse:
        parts = request.path.split("/")
        tenant = parts[1] if len(parts) > 1 else ""
        if request.path.endswith("/.well-known/openid-configuration"):
            return LocalResponse.json_body(self.discovery(tenant))
        if request.path.endswith("/discovery/v2.0/keys"):
            return LocalResponse.json_body(
                {"keys": [KEY.as_dict(private=False)]}
            )
        return LocalResponse.json_body({}, status=404)

    def get(
        self, url: str, params: Any = None, headers: Any = None, **kw: Any
    ) -> _MsalAnswer:
        tenant = url.removeprefix(LOGIN + "/").split("/")[0]
        if url.endswith("/.well-known/openid-configuration"):
            return _MsalAnswer(200, self.discovery(tenant))
        return _MsalAnswer(404, {})

    def post(
        self,
        url: str,
        params: Any = None,
        data: Any = None,
        headers: Any = None,
        **kw: Any,
    ) -> _MsalAnswer:
        self.threads.append(threading.get_ident())
        self.posts.append({"url": url, **(data or {})})
        if self.token_error is not None:
            return _MsalAnswer(400, {"error": self.token_error})
        return _MsalAnswer(
            200,
            {
                "token_type": "Bearer",
                "expires_in": 3599,
                "access_token": "access",
                "id_token": self.id_token(),
                "scope": "email openid profile",
            },
        )

    def close(self) -> None:
        pass


class LocalEntra(Entra):
    def __init__(
        self,
        idp: LocalEntraIdP,
        routing: LoopbackRoutingTransport,
        **kw: Any,
    ) -> None:
        super().__init__(
            client_id=idp.client_id,
            client_secret="secret-1",
            transport=routing,
            **kw,
        )
        self._idp = idp

    def _msal_http(self) -> Any:
        return self._idp


@pytest.fixture
async def entra_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalEntraIdP, LoopbackRoutingTransport]]:
    idp = LocalEntraIdP()
    async with serve_local_tls(tmp_path, idp.handle) as (
        _base,
        _port,
        _ca,
        routing,
    ):
        yield idp, routing


def sent_nonce(start: Any) -> str:
    return parse_qs(urlparse(start.url).query)["nonce"][0]


async def entra_login(
    idp: LocalEntraIdP, provider: Entra, **claims: Any
) -> Any:
    start = await provider.start(REDIRECT)
    idp.nonce = sent_nonce(start)
    idp.id_token_claims = claims
    return await provider.identify(
        OAuthProof(
            code="code-1",
            redirect_uri=REDIRECT,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )


# -- setup validation ----------------------------------------------------------


@pytest.mark.parametrize("bad_tenant", ["", "a/b", " x "])
def test_entra_refuses_invalid_tenant_at_setup(bad_tenant: str) -> None:
    with pytest.raises(OAuthSetupError, match="tenant") as caught:
        Entra(tenant=bad_tenant, client_id="c", client_secret="s")
    assert caught.value.beanie_hint


def test_entra_refuses_string_allowed_tenants_at_setup() -> None:
    with pytest.raises(OAuthSetupError, match="allowed_tenants") as caught:
        Entra(
            allowed_tenants="contoso.onmicrosoft.com",
            client_id="c",
            client_secret="s",
        )
    assert caught.value.beanie_hint


@pytest.mark.parametrize("tenant", ["common", "organizations", "consumers"])
def test_multi_tenant_mode_without_allowed_tenants_does_not_start(
    tenant: str,
) -> None:
    with pytest.raises(InitError, match=tenant) as caught:
        Entra(tenant=tenant, client_id="client-1", client_secret="secret-1")
    assert caught.value.beanie_hint
    assert "allowed_tenants" in caught.value.beanie_hint


# -- sign-in and token validation ----------------------------------------------


async def test_a_person_of_the_tenant_signs_in(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    identity = await entra_login(idp, provider)
    assert identity.provider == "entra"
    assert identity.subject == "u-1"
    assert identity.name == "Ann"


async def test_a_tenant_given_as_a_domain_is_resolved(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=DOMAIN)
    assert (await entra_login(idp, provider)).subject == "u-1"


async def test_msal_sends_the_code_the_secret_and_the_verifier(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    start = await provider.start(REDIRECT)
    idp.nonce = sent_nonce(start)
    await provider.identify(
        OAuthProof(
            code="code-1",
            redirect_uri=REDIRECT,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )
    (post,) = idp.posts
    assert post["code"] == "code-1"
    assert post["redirect_uri"] == REDIRECT
    assert post["code_verifier"] == start.code_verifier
    assert post["client_secret"] == "secret-1"
    assert post["grant_type"] == "authorization_code"


async def test_the_exchange_runs_in_a_thread(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    await entra_login(idp, provider)
    assert idp.threads
    assert threading.get_ident() not in idp.threads


async def test_the_token_endpoint_error_is_a_provider_error(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    idp.token_error = "invalid_grant"
    with pytest.raises(OAuthError) as caught:
        await entra_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "invalid_grant" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "claims, reason",
    [
        ({"aud": "another-client"}, "aud"),
        ({"exp": int(time.time()) - 3600}, "expired"),
        ({"nonce": "another-nonce"}, "token request failed"),
        ({"sub": None}, "token request failed"),
        ({"iss": f"{LOGIN}/{OTHER}/v2.0"}, "iss"),
    ],
    ids=["audience", "expired", "nonce", "no-sub", "issuer"],
)
async def test_msal_does_not_check_so_we_do(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
    claims: dict[str, Any],
    reason: str,
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    with pytest.raises(OAuthError) as caught:
        await entra_login(idp, provider, **claims)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert reason in str(caught.value).lower()


async def test_a_token_signed_with_another_key_is_refused(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    idp.signing_key = OTHER_KEY
    with pytest.raises(OAuthError) as caught:
        await entra_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "signature" in str(caught.value).lower()


async def test_common_mode_accepts_an_allowed_tenant_id(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, allowed_tenants={TENANT})
    assert (await entra_login(idp, provider)).subject == "u-1"


async def test_common_mode_accepts_an_allowed_tenant_domain(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, allowed_tenants={DOMAIN})
    assert (await entra_login(idp, provider)).subject == "u-1"


async def test_common_mode_refuses_a_tenant_that_is_not_allowed(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, allowed_tenants={OTHER})
    with pytest.raises(OAuthError) as caught:
        await entra_login(idp, provider)
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "iss" in str(caught.value)


async def test_common_mode_refuses_a_tid_that_does_not_match_the_issuer(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, allowed_tenants={TENANT})
    with pytest.raises(OAuthError) as caught:
        await entra_login(idp, provider, tid=OTHER)
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "allowed tenant" in str(caught.value)
    assert caught.value.beanie_hint


async def test_common_mode_refuses_a_foreign_issuer_with_an_allowed_tid(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, allowed_tenants={TENANT})
    with pytest.raises(OAuthError) as caught:
        await entra_login(
            idp, provider, iss=f"{LOGIN}/{OTHER}/v2.0", tid=TENANT
        )
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert "iss" in str(caught.value)


async def test_the_error_of_the_exchange_does_not_carry_the_nonces(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    start = await provider.start(REDIRECT)
    idp.nonce = sent_nonce(start)
    idp.id_token_claims = {"nonce": "leaked-nonce-value"}
    with pytest.raises(OAuthError) as caught:
        await provider.identify(
            OAuthProof(
                code="code-1",
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        )
    assert caught.value.beanie_code == PROVIDER_ERROR
    text = str(caught.value)
    assert "leaked-nonce-value" not in text
    assert start.nonce not in text
    assert sent_nonce(start) not in text
    assert caught.value.beanie_hint


async def test_the_request_carries_the_nonce_the_way_msal_checks_it(
    entra_server: tuple[LocalEntraIdP, LoopbackRoutingTransport],
) -> None:
    idp, routing = entra_server
    provider = LocalEntra(idp, routing, tenant=TENANT)
    start = await provider.start(REDIRECT)
    assert (
        sent_nonce(start) == hashlib.sha256(start.nonce.encode()).hexdigest()
    )

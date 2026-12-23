"""GoogleWorkspace OIDC preset against a real local TLS server and google-auth verifier."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from google.auth import transport as google_transport
from joserfc import jwt
from joserfc.jwk import RSAKey

from beanie.auth.oauth import (
    ACCESS_DENIED,
    PROVIDER_ERROR,
    GoogleWorkspace,
    OAuthProof,
)
from beanie.exceptions import OAuthError, OAuthSetupError
from tests.support.oauth_providers import (
    LocalOIDC,
    LoopbackRoutingTransport,
    code_challenge,
    serve_oidc,
)

pytestmark = pytest.mark.unit

REDIRECT = "https://app.example.test/oauth/google-workspace/callback"
GOOGLE = "https://accounts.google.com"
DOMAIN = "example.com"
KID = "workspace-key"


def _signing_key() -> tuple[RSAKey, str]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(private, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM).decode()
    key = RSAKey.import_key(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        {"kid": KID},
    )
    return key, pem


KEY, CERTIFICATE = _signing_key()
OTHER_KEY, _ = _signing_key()


class _CertAnswer(google_transport.Response):
    def __init__(self, data: bytes) -> None:
        self._data = data

    @property
    def status(self) -> int:
        return 200

    @property
    def headers(self) -> dict[str, str]:
        return {}

    @property
    def data(self) -> bytes:
        return self._data


class Certificates(google_transport.Request):
    """Supplies the test signing certificate to google-auth."""

    def __init__(self) -> None:
        self.threads: list[int] = []

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: Any = None,
        headers: Any = None,
        **kw: Any,
    ) -> _CertAnswer:
        self.threads.append(threading.get_ident())
        return _CertAnswer(json.dumps({KID: CERTIFICATE}).encode())


class LocalWorkspace(GoogleWorkspace):
    def __init__(self, certificates: Certificates, **kw: Any) -> None:
        super().__init__(**kw)
        self.certificates = certificates

    def _request(self) -> google_transport.Request:
        return self.certificates


@pytest.fixture
async def workspace_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path, LocalOIDC(issuer=GOOGLE)) as pair:
        yield pair


@pytest.fixture
def certificates() -> Certificates:
    return Certificates()


def make_provider(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
    **kw: Any,
) -> LocalWorkspace:
    server, routing = workspace_server
    kw.setdefault("domain", DOMAIN)
    return LocalWorkspace(
        certificates,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        **kw,
    )


def id_token(idp: LocalOIDC, start_nonce: str, **claims: Any) -> str:
    key = claims.pop("_key", KEY)
    now = int(time.time())
    body: dict[str, Any] = {
        "iss": GOOGLE,
        "sub": "u-1",
        "aud": idp.client_id,
        "azp": idp.client_id,
        "iat": now,
        "exp": now + 600,
        "nonce": start_nonce,
        "email": f"ann@{DOMAIN}",
        "email_verified": True,
        "hd": DOMAIN,
    }
    body.update(claims)
    body = {k: v for k, v in body.items() if v is not None}
    return jwt.encode({"alg": "RS256", "kid": KID}, body, key)


async def workspace_login(
    idp: LocalOIDC, provider: LocalWorkspace, **claims: Any
) -> Any:
    start = await provider.start(REDIRECT)
    code = idp.authorize(
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
    )
    idp.forged_id_token = id_token(idp, start.nonce, **claims)
    return await provider.identify(
        OAuthProof(
            code=code,
            redirect_uri=REDIRECT,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )


@pytest.mark.parametrize("bad_domain", ["", "a@b", "a/b", " x "])
def test_google_workspace_refuses_invalid_domain_at_setup(
    bad_domain: str,
) -> None:
    with pytest.raises(OAuthSetupError, match="domain") as caught:
        GoogleWorkspace(domain=bad_domain, client_id="c", client_secret="s")
    assert caught.value.beanie_hint


def test_google_workspace_refuses_string_allowed_domains_at_setup() -> None:
    with pytest.raises(OAuthSetupError, match="allowed_domains") as caught:
        GoogleWorkspace(
            domain=DOMAIN,
            allowed_domains="example.com",
            client_id="c",
            client_secret="s",
        )
    assert caught.value.beanie_hint


async def test_a_person_of_the_domain_signs_in(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
) -> None:
    idp, _ = workspace_server
    identity = await workspace_login(
        idp, make_provider(workspace_server, certificates)
    )
    assert identity.subject == "u-1"
    assert identity.email == f"ann@{DOMAIN}"
    assert identity.email_verified is True
    assert identity.provider == "google-workspace"


async def test_the_token_is_checked_by_the_library_in_a_thread(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
) -> None:
    idp, _ = workspace_server
    await workspace_login(idp, make_provider(workspace_server, certificates))
    assert certificates.threads
    assert threading.get_ident() not in certificates.threads


async def test_a_token_without_the_hd_claim_is_refused(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
) -> None:
    idp, _ = workspace_server
    with pytest.raises(OAuthError) as caught:
        await workspace_login(
            idp, make_provider(workspace_server, certificates), hd=None
        )
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "allowed Google Workspace domain" in str(caught.value)
    assert caught.value.beanie_hint


async def test_a_token_of_another_domain_is_refused(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
) -> None:
    idp, _ = workspace_server
    with pytest.raises(OAuthError) as caught:
        await workspace_login(
            idp,
            make_provider(workspace_server, certificates),
            hd="other.example",
            email="ann@other.example",
        )
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "allowed Google Workspace domain" in str(caught.value)
    assert caught.value.beanie_hint


async def test_another_domain_is_accepted_when_it_is_allowed(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
) -> None:
    idp, _ = workspace_server
    provider = make_provider(
        workspace_server, certificates, allowed_domains={"other.example"}
    )
    identity = await workspace_login(idp, provider, hd="other.example")
    assert identity.subject == "u-1"


async def test_a_domain_that_is_not_allowed_is_refused(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
) -> None:
    idp, _ = workspace_server
    provider = make_provider(
        workspace_server, certificates, allowed_domains={"other.example"}
    )
    with pytest.raises(OAuthError) as caught:
        await workspace_login(idp, provider, hd="third.example")
    assert caught.value.beanie_code == ACCESS_DENIED
    assert "allowed Google Workspace domain" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "claims, reason",
    [
        ({"aud": "another-client"}, "audience"),
        ({"iss": "https://evil.example.test"}, "issuer"),
        ({"exp": int(time.time()) - 3600}, "expired"),
        ({"nonce": "another-nonce"}, "nonce"),
        ({"sub": None}, "sub"),
        ({"_key": OTHER_KEY}, "signature"),
    ],
    ids=["audience", "issuer", "expired", "nonce", "no-sub", "other-key"],
)
async def test_a_token_that_does_not_pass_a_check_is_refused(
    workspace_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    certificates: Certificates,
    claims: dict[str, Any],
    reason: str,
) -> None:
    idp, _ = workspace_server
    with pytest.raises(OAuthError) as caught:
        await workspace_login(
            idp, make_provider(workspace_server, certificates), **claims
        )
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert reason in str(caught.value).lower()
    if reason != "sub":
        assert caught.value.beanie_hint

"""Generic OIDC provider behavior, setup validation, PKCE, and failure paths."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from joserfc import jwt
from joserfc.jwk import ECKey, RSAKey

from beanie.auth import ProviderIdentity
from beanie.auth.oauth import OIDC, OAuthProof
from beanie.exceptions import OAuthError, OAuthSetupError
from tests.support.auth_providers import b64
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LocalRequest,
    LocalResponse,
    LoopbackRoutingTransport,
    code_challenge,
    serve_oidc,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.unit

REDIRECT = "https://app.example.test/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"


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


async def sign_in(
    idp: LocalOIDC, provider: OIDC, **claims: Any
) -> ProviderIdentity:
    start = await provider.start(REDIRECT)
    code = idp.authorize(
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
        **claims,
    )
    return await provider.identify(
        OAuthProof(
            code=code,
            redirect_uri=REDIRECT,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )


async def refused(coro: Any, reason: str | None = None) -> OAuthError:
    with pytest.raises(OAuthError) as caught:
        await coro
    assert caught.value.beanie_code == "provider_error"
    if reason is not None:
        assert reason.lower() in str(caught.value).lower(), str(caught.value)
    return caught.value


# -- authorization URL and setup validation ------------------------------------


async def test_start_builds_the_authorization_url(provider: OIDC) -> None:
    start = await provider.start(REDIRECT)
    url = urlparse(start.url)
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{ISSUER}/authorize"
    assert query["response_type"] == "code"
    assert query["client_id"] == "client-1"
    assert query["redirect_uri"] == REDIRECT
    assert query["scope"] == "openid email profile"
    assert query["state"] == start.state
    assert query["nonce"] == start.nonce
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"] == code_challenge(start.code_verifier)


async def test_every_start_has_fresh_secrets(provider: OIDC) -> None:
    first = await provider.start(REDIRECT)
    second = await provider.start(REDIRECT)
    for name in ("state", "nonce", "code_verifier"):
        assert getattr(first, name) != getattr(second, name)
        assert len(getattr(first, name)) >= 43


async def test_extra_params_are_added(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        extra_params={"prompt": "select_account"},
        transport=transport,
    )
    start = await custom.start(REDIRECT)
    assert parse_qs(urlparse(start.url).query)["prompt"] == ["select_account"]


def test_extra_params_cannot_replace_the_security_fields() -> None:
    with pytest.raises(OAuthSetupError, match="state"):
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            extra_params={"state": "mine"},
        )


def test_a_plain_http_discovery_url_is_refused() -> None:
    with pytest.raises(OAuthSetupError, match="https"):
        OIDC(
            "fake",
            discovery_url="http://idp.example.test/.well-known/openid-configuration",
            client_id="client-1",
            client_secret="secret-1",
        )


def test_the_name_is_required_and_plain() -> None:
    for bad in ("", "Has Space", "UPPER", "a/b", "x" * 41):
        with pytest.raises(OAuthSetupError, match="name"):
            OIDC(
                bad,
                discovery_url=DISCOVERY,
                client_id="client-1",
                client_secret="secret-1",
            )


def test_an_oidc_provider_needs_a_client_id_and_a_secret() -> None:
    for client_id, secret in (("", "s"), ("c", ""), ("", "")):
        with pytest.raises(OAuthSetupError, match="client_id and client_sec"):
            OIDC(
                "fake",
                discovery_url=DISCOVERY,
                client_id=client_id,
                client_secret=secret,
            )


def test_an_oidc_provider_needs_the_openid_scope() -> None:
    with pytest.raises(OAuthSetupError, match="need 'openid'"):
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="c",
            client_secret="s",
            scopes=("email",),
        )


def test_scopes_given_as_text_are_split_not_cut_into_letters() -> None:
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id="c",
        client_secret="s",
        scopes="openid email",
    )
    assert custom.scopes == ("openid", "email")


def test_the_secret_is_not_in_the_repr(provider: OIDC) -> None:
    assert "secret-1" not in repr(provider)


# -- identify and ID token validation ------------------------------------------


async def test_identify_gives_the_identity(
    idp: LocalOIDC, provider: OIDC
) -> None:
    identity = await sign_in(idp, provider)
    assert identity == ProviderIdentity(
        provider="fake",
        subject="u-1",
        email="ann@example.com",
        email_verified=True,
        name="Ann",
        profile={"name": "Ann"},
    )


async def test_the_verifier_goes_to_the_token_endpoint(
    idp: LocalOIDC, provider: OIDC
) -> None:
    await sign_in(idp, provider)
    form = idp.token_calls[0]
    assert form["grant_type"] == "authorization_code"
    assert form["redirect_uri"] == REDIRECT
    assert form["client_id"] == "client-1"
    assert "code_verifier" in form


async def test_email_verified_as_text_is_understood(
    idp: LocalOIDC, provider: OIDC
) -> None:
    identity = await sign_in(idp, provider, email_verified="true")
    assert identity.email_verified is True
    identity = await sign_in(idp, provider, sub="u-2", email_verified="false")
    assert identity.email_verified is False


async def test_an_unverified_email_stays_unverified(
    idp: LocalOIDC, provider: OIDC
) -> None:
    identity = await sign_in(idp, provider, email_verified=False)
    assert identity.email_verified is False


async def test_no_email_is_fine(idp: LocalOIDC, provider: OIDC) -> None:
    identity = await sign_in(idp, provider, email=None)
    assert identity.email is None
    assert identity.email_verified is False


async def test_an_empty_email_is_never_verified(
    idp: LocalOIDC, provider: OIDC
) -> None:
    identity = await sign_in(idp, provider, email="", email_verified=True)
    assert identity.email is None
    assert identity.email_verified is False


async def test_discovery_is_fetched_once(
    idp: LocalOIDC, provider: OIDC
) -> None:
    await sign_in(idp, provider)
    await sign_in(idp, provider, sub="u-2")
    assert idp.discovery_calls == 1


async def test_a_code_works_once(idp: LocalOIDC, provider: OIDC) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
    )
    proof = OAuthProof(
        code=code,
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_verifier=start.code_verifier,
    )
    assert (await provider.identify(proof)).subject == "u-1"
    await refused(provider.identify(proof), "invalid_grant")


async def test_a_wrong_verifier_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
    )
    other = await provider.start(REDIRECT)
    await refused(
        provider.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=other.code_verifier,
            )
        ),
        "invalid_grant",
    )


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"aud": "another-client"}, "aud"),
        ({"aud": ["another-client"]}, "aud"),
        ({"iss": "https://evil.example.test"}, "iss"),
        ({"exp": int(time.time()) - 3600}, "expired"),
        ({"nonce": "not-the-nonce"}, "nonce"),
        ({"sub": ""}, "sub"),
        ({"sub": "x" * 256}, "sub"),
    ],
)
async def test_a_bad_id_token_is_refused(
    idp: LocalOIDC,
    provider: OIDC,
    overrides: dict[str, object],
    reason: str,
) -> None:
    idp.id_token_overrides = overrides
    await refused(sign_in(idp, provider), reason)


@pytest.mark.parametrize(
    "missing", ["iss", "aud", "exp", "iat", "sub", "nonce"]
)
async def test_a_missing_required_claim_is_refused(
    idp: LocalOIDC, provider: OIDC, missing: str
) -> None:
    idp.drop_id_token_claims = (missing,)
    await refused(sign_in(idp, provider), missing)


async def test_a_token_signed_by_another_key_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.signing_key = RSAKey.generate_key(2048, {"kid": "key-1"})
    await refused(sign_in(idp, provider), "signature")


async def test_alg_none_is_refused(idp: LocalOIDC, provider: OIDC) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(redirect_uri=REDIRECT, nonce=start.nonce)
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": idp.client_id,
        "sub": "u-1",
        "iat": now,
        "exp": now + 60,
        "nonce": start.nonce,
    }
    idp.forged_id_token = ".".join(
        [b64({"alg": "none", "typ": "JWT"}), b64(claims), "AAAA"]
    )
    await refused(
        provider.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        ),
        "algorithm is not accepted",
    )


async def test_a_token_endpoint_error_is_a_provider_error(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.token_error = "invalid_grant"
    await refused(sign_in(idp, provider), "invalid_grant")


# -- discovery, key set, and token endpoint failure paths ----------------------


async def test_discovery_with_another_issuer_is_refused(
    tmp_path: Path,
) -> None:
    other = LocalOIDC(issuer="https://other.example.test")
    async with serve_oidc(tmp_path, other) as (_, transport):
        custom = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=other.client_id,
            client_secret=other.client_secret,
            transport=transport,
        )
        await refused(custom.start(REDIRECT), "issuer")


async def test_unreachable_discovery_endpoint_is_a_provider_error() -> None:
    port = closed_port()
    async with httpx2.AsyncHTTPTransport(trust_env=False) as transport:
        custom = OIDC(
            "fake",
            discovery_url=f"https://{LOCALHOST}:{port}/.well-known/openid-configuration",
            client_id="client-1",
            client_secret="secret-1",
            transport=transport,
        )
        error = await refused(custom.start(REDIRECT))
    assert "could not be fetched" in str(error)


@pytest.mark.parametrize(
    "response, reason",
    [
        (LocalResponse(status=500), "HTTP 500"),
        (LocalResponse(status=200, body=b"<html>"), "is not JSON"),
        (LocalResponse.json_body(["a", "list"]), "is not an object"),
    ],
)
async def test_an_unusable_discovery_document_is_a_provider_error(
    idp: LocalOIDC,
    provider: OIDC,
    response: LocalResponse,
    reason: str,
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/.well-known/openid-configuration":
            return response
        return None

    idp.response_override = override
    error = await refused(provider.start(REDIRECT))
    assert reason in str(error)


async def test_a_discovery_document_with_an_endpoint_that_is_not_https(
    idp: LocalOIDC, provider: OIDC
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/.well-known/openid-configuration":
            document = idp.discovery()
            document["token_endpoint"] = "http://idp.example.test/token"
            return LocalResponse.json_body(document)
        return None

    idp.response_override = override
    error = await refused(provider.start(REDIRECT))
    assert "no https token_endpoint" in str(error)


async def test_a_discovery_url_without_the_standard_suffix_needs_the_issuer(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/custom/discovery":
            return LocalResponse.json_body(server.discovery())
        return None

    server.response_override = override
    with pytest.raises(OAuthSetupError, match="issuer"):
        OIDC(
            "fake",
            discovery_url=f"{ISSUER}/custom/discovery",
            client_id=server.client_id,
            client_secret=server.client_secret,
            transport=transport,
        )
    custom = OIDC(
        "fake",
        discovery_url=f"{ISSUER}/custom/discovery",
        issuer=ISSUER,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )
    start = await custom.start(REDIRECT)
    assert start.url.startswith(f"{ISSUER}/authorize")


async def test_the_document_of_another_issuer_is_refused_whatever_the_url(
    tmp_path: Path,
) -> None:
    evil = LocalOIDC(issuer="https://evil.example.test")

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/custom/discovery":
            return LocalResponse.json_body(evil.discovery())
        return None

    evil.response_override = override
    async with serve_oidc(tmp_path, evil) as (_, transport):
        custom = OIDC(
            "fake",
            discovery_url=f"{ISSUER}/custom/discovery",
            issuer=ISSUER,
            client_id=evil.client_id,
            client_secret=evil.client_secret,
            transport=transport,
        )
        error = await refused(custom.start(REDIRECT))
    assert "issuer" in str(error)


async def test_a_key_set_that_is_not_valid_is_a_provider_error(
    idp: LocalOIDC, provider: OIDC
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/jwks":
            return LocalResponse.json_body({"keys": "not a list"})
        return None

    idp.response_override = override
    error = await refused(sign_in(idp, provider))
    assert "key set is not valid" in str(error)


async def test_a_token_answer_without_an_id_token_is_a_provider_error(
    idp: LocalOIDC, provider: OIDC
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/token":
            return LocalResponse.json_body(
                {"access_token": "a", "token_type": "Bearer"}
            )
        return None

    idp.response_override = override
    error = await refused(sign_in(idp, provider))
    assert "no id_token" in str(error)


async def test_several_audiences_need_our_client_as_the_azp(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {
        "aud": [idp.client_id, "another-client"],
        "azp": "another-client",
    }
    error = await refused(sign_in(idp, provider))
    assert "wrong azp" in str(error)

    idp.id_token_overrides = {
        "aud": [idp.client_id, "another-client"],
        "azp": idp.client_id,
    }
    identity = await sign_in(idp, provider)
    assert identity.subject == "u-1"


async def test_one_audience_with_a_wrong_azp_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"azp": "other"}
    error = await refused(sign_in(idp, provider))
    assert "azp" in str(error)


async def test_one_audience_with_our_azp_is_fine(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"azp": idp.client_id}
    identity = await sign_in(idp, provider)
    assert identity.subject == "u-1"


# -- client authentication method and signing algorithm negotiation ------------


@pytest.mark.parametrize(
    "listed, expect_basic",
    [
        (None, True),
        (["client_secret_post"], False),
        (["private_key_jwt"], True),
        (["client_secret_basic", "client_secret_post"], True),
    ],
    ids=[
        "omitted",
        "post-only",
        "unsupported-falls-back",
        "both-prefers-basic",
    ],
)
async def test_client_authentication_method_follows_discovery(
    tmp_path: Path,
    listed: list[str] | None,
    expect_basic: bool,
) -> None:
    server = LocalOIDC(
        auth_methods=("client_secret_basic", "client_secret_post")
    )

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/.well-known/openid-configuration":
            doc = server.discovery()
            if listed is None:
                doc.pop("token_endpoint_auth_methods_supported", None)
            else:
                doc["token_endpoint_auth_methods_supported"] = listed
            return LocalResponse.json_body(doc)
        return None

    server.response_override = override
    async with serve_oidc(tmp_path, server) as (_, transport):
        custom = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=server.client_id,
            client_secret=server.client_secret,
            transport=transport,
        )
        identity = await sign_in(server, custom)
    assert identity.subject == "u-1"
    has_basic = "authorization" in server.token_headers[0]
    assert has_basic is expect_basic


async def test_signing_algorithms_default_to_rs256_and_accept_es256(
    tmp_path: Path,
) -> None:
    ec_key = ECKey.generate_key("P-256", {"kid": "ec-1"})
    server = LocalOIDC()

    def override_es256(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/.well-known/openid-configuration":
            doc = server.discovery()
            doc["id_token_signing_alg_values_supported"] = ["ES256", "RS256"]
            return LocalResponse.json_body(doc)
        if request.path == "/jwks":
            return LocalResponse.json_body(
                {
                    "keys": [
                        server.key.as_dict(private=False),
                        ec_key.as_dict(private=False),
                    ]
                }
            )
        return None

    server.response_override = override_es256
    async with serve_oidc(tmp_path, server) as (_, transport):
        custom = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=server.client_id,
            client_secret=server.client_secret,
            transport=transport,
        )
        start = await custom.start(REDIRECT)
        code = server.authorize(
            redirect_uri=REDIRECT,
            nonce=start.nonce,
            code_challenge=code_challenge(start.code_verifier),
        )
        now = int(time.time())
        server.forged_id_token = jwt.encode(
            {"alg": "ES256", "kid": "ec-1"},
            {
                "iss": ISSUER,
                "aud": server.client_id,
                "sub": "u-ec",
                "iat": now,
                "exp": now + 600,
                "nonce": start.nonce,
            },
            ec_key,
            algorithms=["ES256"],
        )
        identity = await custom.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        )
    assert identity.subject == "u-ec"


async def test_a_body_is_read_in_pieces_and_stops_at_the_limit(
    idp: LocalOIDC, provider: OIDC
) -> None:
    pieces: list[int] = []

    def endless_chunks() -> Iterator[bytes]:
        for _ in range(200):
            pieces.append(1)
            yield b"x" * 100_000

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/.well-known/openid-configuration":
            return LocalResponse(status=200, chunks=endless_chunks())
        return None

    idp.response_override = override
    error = await refused(provider.start(REDIRECT))
    assert "too big" in str(error)
    assert len(pieces) < 60


class MonotonicClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.parametrize(
    "bad", [0, -1.0, float("inf"), float("nan"), True, False, "30"]
)
def test_oidc_rejects_invalid_total_timeout(bad: Any) -> None:
    with pytest.raises(OAuthSetupError, match="total_timeout") as caught:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            total_timeout=bad,
        )
    assert caught.value.beanie_hint is not None
    assert "total_timeout" in caught.value.beanie_hint


async def test_metadata_refreshes_after_ttl_with_explicit_clock(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    clock = MonotonicClock()
    discovery_hits = 0

    def count_discovery(request: LocalRequest) -> LocalResponse | None:
        nonlocal discovery_hits
        if request.path == "/.well-known/openid-configuration":
            discovery_hits += 1
        return None

    server.response_override = count_discovery
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
        clock=clock,
    )

    await custom.metadata()
    assert discovery_hits == 1

    clock.advance(3599.0)
    await custom.metadata()
    assert discovery_hits == 1

    clock.advance(2.0)
    await custom.metadata()
    assert discovery_hits == 2


async def test_jwks_refresh_pause_and_revoked_key_rejected_after_ttl(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    clock = MonotonicClock()
    jwks_hits = 0

    def count_jwks(request: LocalRequest) -> LocalResponse | None:
        nonlocal jwks_hits
        if request.path == "/jwks":
            jwks_hits += 1
        return None

    server.response_override = count_jwks
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
        clock=clock,
    )

    identity = await sign_in(server, custom)
    assert identity.subject == "u-1"
    assert jwks_hits == 1

    # Rotate to a new key (revoking first_key from /jwks)
    second_key = RSAKey.generate_key(2048, {"kid": "key-2"})
    server.key = second_key
    server.kid = "key-2"

    # Within JWKS_REFRESH_PAUSE (60s): unknown key does not trigger a refetch
    clock.advance(10.0)
    await refused(sign_in(server, custom), "id token")
    assert jwks_hits == 1

    # Past JWKS_REFRESH_PAUSE (70s total < 3600s TTL): unknown kid refetches and succeeds
    clock.advance(60.0)
    rotated = await sign_in(server, custom)
    assert rotated.subject == "u-1"
    assert jwks_hits == 2

    # Rotate to a third key (revoking second_key) and advance past METADATA_TTL (3600s)
    third_key = RSAKey.generate_key(2048, {"kid": "key-3"})
    server.key = third_key
    server.kid = "key-3"
    clock.advance(3601.0)
    start = await custom.start(REDIRECT)
    code = server.authorize(
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
    )
    now = int(time.time())
    server.forged_id_token = jwt.encode(
        {"alg": "RS256", "kid": second_key.kid},
        {
            "iss": ISSUER,
            "aud": server.client_id,
            "sub": "u-revoked",
            "iat": now,
            "exp": now + 600,
            "nonce": start.nonce,
        },
        second_key,
        algorithms=["RS256"],
    )
    await refused(
        custom.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        ),
        "id token",
    )
    assert jwks_hits == 3

    # Signing in with the third key succeeds using the refreshed JWKS
    server.forged_id_token = None
    refreshed = await sign_in(server, custom)
    assert refreshed.subject == "u-1"


async def test_slow_stream_cuts_off_at_total_timeout(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    pieces: list[int] = []

    def slow_chunks() -> Iterator[bytes]:
        for _ in range(40):
            pieces.append(1)
            time.sleep(0.05)
            yield b'{"issuer":'

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/.well-known/openid-configuration":
            return LocalResponse(status=200, chunks=slow_chunks())
        return None

    server.response_override = override
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
        total_timeout=0.15,
    )
    started = time.monotonic()
    error = await refused(custom.start(REDIRECT), "took too long")
    elapsed = time.monotonic() - started
    assert error.beanie_hint is not None
    assert "availability" in error.beanie_hint
    assert elapsed < 2.0
    assert len(pieces) < 20


async def test_discovery_coalesces_concurrent_requests(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )
    docs = await asyncio.gather(*(custom.metadata() for _ in range(5)))
    assert server.discovery_calls == 1
    assert all(doc["issuer"] == ISSUER for doc in docs)


async def test_discovery_pauses_retries_after_failure_then_recovers(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    available = False
    hits = 0

    def override(request: LocalRequest) -> LocalResponse | None:
        nonlocal hits
        if request.path == "/.well-known/openid-configuration":
            hits += 1
            if not available:
                return LocalResponse(status=503, body=b"down")
        return None

    server.response_override = override
    now = [100.0]
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
        clock=lambda: now[0],
    )

    first = await refused(custom.metadata(), "503")
    assert hits == 1
    assert first.beanie_hint is not None

    # During the 5-second pause, repeated lookups fail immediately without hitting the provider.
    now[0] += 4.0
    cached = await refused(custom.metadata(), "503")
    assert hits == 1
    assert cached.beanie_hint is not None
    assert DISCOVERY in cached.beanie_hint
    assert "pause" in cached.beanie_hint

    # Once the pause elapses, discovery retries and recovers.
    available = True
    now[0] += 1.5
    doc = await custom.metadata()
    assert hits == 2
    assert doc["issuer"] == ISSUER


async def test_basic_auth_refuses_surrogate_in_credentials(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    server.auth_methods = ("client_secret_basic",)
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret="bad-\ud800-secret",
        transport=transport,
    )
    start = await custom.start(REDIRECT)
    code = server.authorize(
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
    )
    error = await refused(
        custom.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        ),
        "Basic authentication cannot carry",
    )
    assert error.beanie_hint is not None


async def test_jwks_coalesces_concurrent_requests(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )
    await custom.metadata()
    key_sets = await asyncio.gather(*(custom._key_set() for _ in range(5)))
    assert server.jwks_calls == 1
    assert all(ks is key_sets[0] for ks in key_sets)


async def test_jwks_pauses_retries_after_failure_then_recovers(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    server, transport = oidc_server
    available = False
    jwks_hits = 0

    def override(request: LocalRequest) -> LocalResponse | None:
        nonlocal jwks_hits
        if request.path == "/jwks":
            jwks_hits += 1
            if not available:
                return LocalResponse(status=503, body=b"down")
        return None

    server.response_override = override
    now = [100.0]
    custom = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
        clock=lambda: now[0],
    )

    first = await refused(custom._key_set(), "503")
    assert jwks_hits == 1
    assert first.beanie_hint is not None

    # During the 5-second pause, repeated lookups fail without hitting /jwks.
    now[0] += 4.0
    cached = await refused(custom._key_set(), "503")
    assert jwks_hits == 1
    assert cached.beanie_hint is not None
    assert "jwks_uri" in cached.beanie_hint
    assert "pause" in cached.beanie_hint

    # Once the pause elapses, /jwks retries and recovers.
    available = True
    now[0] += 1.5
    keys = await custom._key_set()
    assert jwks_hits == 2
    assert keys is not None

    # Past JWKS_REFRESH_PAUSE, a failing refresh also pauses before retrying.
    available = False
    now[0] += 70.0
    await refused(custom._key_set(refresh=True), "503")
    assert jwks_hits == 3
    now[0] += 3.0
    await refused(custom._key_set(refresh=True), "503")
    assert jwks_hits == 3
    available = True
    now[0] += 3.0
    refreshed = await custom._key_set(refresh=True)
    assert jwks_hits == 4
    assert refreshed is not None

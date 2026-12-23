"""Shared provider HTTP fetch behavior for JWKSCache (ExternalJWTStrategy) and OIDC over real local HTTPS."""

import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from beanie.auth import (
    Auth,
    Credential,
    Identifier,
    Identifiers,
    IdentifyReason,
    MFARealm,
    RequestInfo,
    SocialAccount,
    SocialSettings,
    Token,
    User,
)
from beanie.auth.external import ExternalJWTStrategy, JWKSCache, Lookup
from beanie.auth.oauth import OIDC, OAuthProof
from beanie.exceptions import OAuthError
from tests.support.auth_providers import (
    EXTERNAL_AUDIENCE,
    EXTERNAL_ISSUER,
    EXTERNAL_PROVIDER,
    Respond,
    answer,
    by_hand,
    serve_jwks,
    serve_routes,
)
from tests.support.database import init
from tests.support.process import IMPORT_BLOCKER, REPOSITORY
from tests.support.servers import closed_url

pytestmark = pytest.mark.feature


class FetchUser(User):
    pass


class FetchIdentifier(Identifier):
    pass


class FetchToken(Token):
    pass


class FetchSocial(SocialAccount):
    pass


def make_auth() -> Auth[FetchUser]:
    return Auth(
        user_model=FetchUser,
        identifier_model=FetchIdentifier,
        token_model=FetchToken,
        identifiers=[Identifiers.email()],
        social=SocialSettings(social_model=FetchSocial),
        mfa=MFARealm.disabled(),
    )


def sample_token() -> str:
    return by_hand(
        {"alg": "RS256", "kid": "k1", "typ": "at+jwt"},
        {"iss": EXTERNAL_ISSUER, "sub": "u1", "aud": EXTERNAL_AUDIENCE},
    )


REFUSED_RESPONSES: dict[str, tuple[Respond, str]] = {
    "not-200": (
        answer("503 Service Unavailable", b""),
        "answered with HTTP 503",
    ),
    "redirect": (
        answer("302 Found", b"", "Location: https://elsewhere.example/jwks"),
        "answered with HTTP 302",
    ),
    "too-big": (
        answer("200 OK", b'{"pad": "' + b"x" * 1_200_000 + b'"}'),
        "is too big",
    ),
    "not-json": (answer("200 OK", b"<html>"), "is not JSON"),
    "not-an-object": (answer("200 OK", b"[1, 2]"), "is not an object"),
    "nested-too-deep": (
        answer("200 OK", b"[" * 100_000 + b"]" * 100_000),
        "is not JSON",
    ),
}


@pytest.mark.parametrize("name", REFUSED_RESPONSES)
async def test_jwks_and_oidc_refuse_provider_answers_with_shared_reasons(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    respond, phrase = REFUSED_RESPONSES[name]
    async with (
        init(FetchUser, FetchIdentifier, FetchToken, FetchSocial),
        serve_jwks(tmp_path, respond) as (url, transport),
    ):
        auth = make_auth()
        strategy = ExternalJWTStrategy(
            JWKSCache(url, transport=transport),
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
        )
        with caplog.at_level(logging.WARNING, logger="beanie.auth.external"):
            result = await strategy.identify(
                auth,
                Credential(value=sample_token(), transport="bearer"),
                RequestInfo(),
            )
        assert result.principal is None
        assert result.reason == IdentifyReason.UNAVAILABLE
        assert f"the JWKS {phrase}" in caplog.text

        provider = OIDC(
            "fake",
            discovery_url=url,
            issuer=url.removesuffix("/.well-known/jwks.json"),
            client_id="client",
            client_secret="secret",
            transport=transport,
        )
        with pytest.raises(OAuthError) as caught:
            await provider.metadata()
        assert caught.value.beanie_code == "provider_error"
        assert caught.value.reason == f"the discovery document {phrase}"
        assert caught.value.beanie_hint


async def test_jwks_cuts_a_slow_streaming_answer_by_total_timeout(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def slow_respond(writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{")
        await writer.drain()
        await asyncio.sleep(3)

    async with (
        init(FetchUser, FetchIdentifier, FetchToken, FetchSocial),
        serve_jwks(tmp_path, slow_respond) as (url, transport),
    ):
        auth = make_auth()
        strategy = ExternalJWTStrategy(
            JWKSCache(url, transport=transport, timeout=0.3),
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
        )
        with caplog.at_level(logging.WARNING, logger="beanie.auth.external"):
            result = await strategy.identify(
                auth,
                Credential(value=sample_token(), transport="bearer"),
                RequestInfo(),
            )
        assert result.reason == IdentifyReason.UNAVAILABLE
        assert "the JWKS took too long" in caplog.text


async def test_network_failure_returns_unavailable_for_jwks_and_provider_error_for_oidc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = f"{closed_url('https')}/.well-known/jwks.json"
    async with init(FetchUser, FetchIdentifier, FetchToken, FetchSocial):
        auth = make_auth()
        strategy = ExternalJWTStrategy(
            JWKSCache(url),
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
        )
        with caplog.at_level(logging.WARNING, logger="beanie.auth.external"):
            result = await strategy.identify(
                auth,
                Credential(value=sample_token(), transport="bearer"),
                RequestInfo(),
            )
        assert result.reason == IdentifyReason.UNAVAILABLE
        assert "the JWKS could not be fetched:" in caplog.text

        provider = OIDC(
            "fake",
            discovery_url=url,
            issuer=url.removesuffix("/.well-known/jwks.json"),
            client_id="client",
            client_secret="secret",
        )
        with pytest.raises(OAuthError) as caught:
            await provider.metadata()
        assert caught.value.beanie_code == "provider_error"
        assert caught.value.reason.startswith(
            "the discovery document could not be fetched: "
        )
        assert caught.value.beanie_hint


async def test_oidc_error_body_nested_too_deep_is_still_a_provider_error(
    tmp_path: Path,
) -> None:
    body = b"[" * 100_000 + b"]" * 100_000
    async with serve_jwks(tmp_path, answer("400 Bad Request", body)) as (
        url,
        transport,
    ):
        provider = OIDC(
            "fake",
            discovery_url=url,
            issuer=url.removesuffix("/.well-known/jwks.json"),
            client_id="client",
            client_secret="secret",
            transport=transport,
        )
        with pytest.raises(OAuthError) as caught:
            await provider.metadata()
    assert caught.value.beanie_code == "provider_error"
    assert caught.value.reason == (
        "the discovery document answered with HTTP 400"
    )
    assert caught.value.beanie_hint


async def test_oidc_token_post_sends_form_and_handles_large_or_cut_error_body(
    tmp_path: Path,
) -> None:
    requests: list[bytes] = []
    holder: dict[str, str] = {}
    mode = {"kind": "large_error"}

    async def cut_error(writer: asyncio.StreamWriter) -> None:
        writer.write(
            b"HTTP/1.1 400 Bad Request\r\nContent-Length: 100\r\n"
            b"Connection: close\r\n\r\n"
            b'{"error": "invalid_gr'
        )
        await writer.drain()

    def route(path: str) -> Respond:
        base = holder["base"]
        if path == "/.well-known/openid-configuration":
            return answer(
                "200 OK",
                json.dumps(
                    {
                        "issuer": base,
                        "authorization_endpoint": f"{base}/authorize",
                        "token_endpoint": f"{base}/token",
                        "jwks_uri": f"{base}/jwks",
                        "response_types_supported": ["code"],
                        "subject_types_supported": ["public"],
                        "id_token_signing_alg_values_supported": ["RS256"],
                    }
                ).encode(),
            )
        if path == "/token":
            if mode["kind"] == "large_error":
                return answer(
                    "400 Bad Request",
                    b'{"error": "invalid_grant"}' + b" " * 5000,
                )
            return cut_error
        return answer("404 Not Found", b"")

    proof = OAuthProof(
        code="code-1",
        redirect_uri="https://app.example/cb",
        nonce="n-1",
        code_verifier="v" * 43,
    )
    async with serve_routes(tmp_path, route, requests) as (base, transport):
        holder["base"] = base
        provider = OIDC(
            "fake",
            discovery_url=f"{base}/.well-known/openid-configuration",
            client_id="client-1",
            client_secret="secret-1",
            transport=transport,
        )
        with pytest.raises(OAuthError) as first_error:
            await provider.identify(proof)
        assert first_error.value.beanie_code == "provider_error"
        assert "invalid_grant" in first_error.value.reason

        mode["kind"] = "cut_error"
        with pytest.raises(OAuthError) as second_error:
            await provider.identify(proof)
        assert second_error.value.beanie_code == "provider_error"
        assert "HTTP 400" in second_error.value.reason

    post_requests = [raw for raw in requests if raw.startswith(b"POST /token")]
    assert len(post_requests) == 2
    head, _, body = post_requests[0].partition(b"\r\n\r\n")
    assert b"grant_type=authorization_code" in body
    assert b"code=code-1" in body
    assert b"content-type: application/x-www-form-urlencoded" in head.lower()


async def test_a_good_json_object_answer_is_read_by_both_callers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[str] = []

    async def respond(writer: asyncio.StreamWriter) -> None:
        seen.append("asked")
        await answer("200 OK", b'{"keys": []}')(writer)

    async with (
        init(FetchUser, FetchIdentifier, FetchToken, FetchSocial),
        serve_jwks(tmp_path, respond) as (url, transport),
    ):
        base = url.removesuffix("/.well-known/jwks.json")
        provider = OIDC(
            "fake",
            discovery_url=url,
            issuer=base,
            client_id="client",
            client_secret="secret",
            transport=transport,
        )
        with pytest.raises(
            OAuthError, match="issuer of the discovery"
        ) as caught:
            await provider.metadata()
        assert caught.value.beanie_code == "provider_error"

        auth = make_auth()
        strategy = ExternalJWTStrategy(
            JWKSCache(url, transport=transport),
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
        )
        with caplog.at_level(logging.WARNING, logger="beanie.auth.external"):
            result = await strategy.identify(
                auth,
                Credential(value=sample_token(), transport="bearer"),
                RequestInfo(),
            )
        assert result.reason == IdentifyReason.UNAVAILABLE
        assert "no usable" in caplog.text
    assert seen == ["asked", "asked"]


def test_without_httpx2_importing_external_names_the_auth_jwt_extra() -> None:
    code = (
        "import importlib.abc, sys\nBLOCKED = {'httpx2'}\n"
        + IMPORT_BLOCKER
        + """
try:
    import beanie.auth.external
except BaseException as error:
    print(type(error).__name__ + ": " + str(error))
"""
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.startswith("MissingDependencyError: ")
    assert "pip install 'beanie[auth-jwt]'" in done.stdout

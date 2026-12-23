"""Google OIDC and GitHub OAuth providers against real local TLS servers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest

from beanie.auth import ProviderIdentity
from beanie.auth.oauth import AuthorizationRequest, GitHub, Google, OAuthProof
from beanie.exceptions import OAuthError, OAuthSetupError
from tests.support.oauth_providers import (
    LocalGitHub,
    LocalOIDC,
    LocalRequest,
    LocalResponse,
    LoopbackRoutingTransport,
    code_challenge,
    serve_github,
    serve_oidc,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.unit

GOOGLE_REDIRECT = "https://app.example.test/oauth/google/callback"
GOOGLE = "https://accounts.google.com"
GH_REDIRECT = "https://app.example.test/oauth/github/callback"


# -- Google --------------------------------------------------------------------


@pytest.fixture
async def google_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path, LocalOIDC(issuer=GOOGLE)) as pair:
        yield pair


@pytest.fixture
def google_idp(
    google_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return google_server[0]


@pytest.fixture
def google(
    google_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> Google:
    server, transport = google_server
    return Google(
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )


async def google_login(
    idp: LocalOIDC, provider: Google, **claims: Any
) -> ProviderIdentity:
    start = await provider.start(GOOGLE_REDIRECT)
    code = idp.authorize(
        redirect_uri=GOOGLE_REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
        **claims,
    )
    return await provider.identify(
        OAuthProof(
            code=code,
            redirect_uri=GOOGLE_REDIRECT,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )


def test_google_has_its_name_and_discovery() -> None:
    provider = Google(client_id="a", client_secret="b")
    assert provider.name == "google"
    assert (
        provider.discovery_url
        == "https://accounts.google.com/.well-known/openid-configuration"
    )


def test_google_name_can_be_changed() -> None:
    assert (
        Google(client_id="a", client_secret="b", name="gmail").name == "gmail"
    )


async def test_google_login(google_idp: LocalOIDC, google: Google) -> None:
    identity = await google_login(google_idp, google)
    assert identity.provider == "google"
    assert identity.subject == "u-1"
    assert identity.email == "ann@example.com"
    assert identity.email_verified is True


async def test_google_iss_without_the_scheme_is_accepted(
    google_idp: LocalOIDC, google: Google
) -> None:
    google_idp.id_token_overrides = {"iss": "accounts.google.com"}
    assert (await google_login(google_idp, google)).subject == "u-1"


async def test_google_another_iss_is_refused(
    google_idp: LocalOIDC, google: Google
) -> None:
    google_idp.id_token_overrides = {"iss": "https://evil.example.test"}
    with pytest.raises(OAuthError) as caught:
        await google_login(google_idp, google)
    assert caught.value.beanie_code == "provider_error"
    assert "iss" in str(caught.value)


async def test_google_start_url(google: Google) -> None:
    start = await google.start(GOOGLE_REDIRECT)
    url = urlparse(start.url)
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{GOOGLE}/authorize"
    assert parse_qs(url.query)["scope"] == ["openid email profile"]


# -- GitHub --------------------------------------------------------------------


@pytest.fixture
async def github_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalGitHub, LoopbackRoutingTransport]]:
    async with serve_github(tmp_path) as pair:
        yield pair


@pytest.fixture
def gh_idp(
    github_server: tuple[LocalGitHub, LoopbackRoutingTransport],
) -> LocalGitHub:
    return github_server[0]


@pytest.fixture
def github(
    github_server: tuple[LocalGitHub, LoopbackRoutingTransport],
) -> GitHub:
    server, transport = github_server
    return GitHub(
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )


async def github_proof(
    idp: LocalGitHub, provider: GitHub
) -> tuple[AuthorizationRequest, OAuthProof]:
    start = await provider.start(GH_REDIRECT)
    code = idp.authorize(
        redirect_uri=GH_REDIRECT, challenge=code_challenge(start.code_verifier)
    )
    return start, OAuthProof(
        code=code,
        redirect_uri=GH_REDIRECT,
        nonce=start.nonce,
        code_verifier=start.code_verifier,
    )


async def test_github_start_url(github: GitHub) -> None:
    start = await github.start(GH_REDIRECT)
    url = urlparse(start.url)
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert (
        f"{url.scheme}://{url.netloc}{url.path}"
        == "https://github.com/login/oauth/authorize"
    )
    assert query["client_id"] == "gh-client"
    assert query["redirect_uri"] == GH_REDIRECT
    assert query["scope"] == "read:user user:email"
    assert query["state"] == start.state
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"] == code_challenge(start.code_verifier)
    assert "nonce" not in query


async def test_github_login(gh_idp: LocalGitHub, github: GitHub) -> None:
    _, proof = await github_proof(gh_idp, github)
    identity = await github.identify(proof)
    assert identity == ProviderIdentity(
        provider="github",
        subject="4242",
        email="ann@example.com",
        email_verified=True,
        name="Ann",
        profile={"name": "Ann", "login": "ann"},
    )


async def test_github_asks_for_json(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    _, proof = await github_proof(gh_idp, github)
    await github.identify(proof)
    assert "application/json" in gh_idp.token_requests[0].headers["accept"]


async def test_github_api_calls_follow_the_docs(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    _, proof = await github_proof(gh_idp, github)
    await github.identify(proof)
    paths = [r.path for r in gh_idp.api_requests]
    assert paths == ["/user", "/user/emails"]
    for request in gh_idp.api_requests:
        assert request.headers["authorization"] == "Bearer gho_token"
        assert request.headers["accept"] == "application/vnd.github+json"
        assert request.headers["x-github-api-version"] == "2026-03-10"
        assert request.headers["user-agent"]


async def test_github_the_subject_is_the_id_not_the_login(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    _, proof = await github_proof(gh_idp, github)
    first = await github.identify(proof)
    gh_idp.user = {**gh_idp.user, "login": "ann-renamed"}
    _, proof = await github_proof(gh_idp, github)
    second = await github.identify(proof)
    assert first.subject == second.subject == "4242"


async def test_github_an_unverified_primary_gives_no_email(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    gh_idp.emails = [
        {
            "email": "ann@example.com",
            "primary": True,
            "verified": False,
            "visibility": "private",
        },
        {
            "email": "other@example.com",
            "primary": False,
            "verified": True,
            "visibility": None,
        },
    ]
    _, proof = await github_proof(gh_idp, github)
    identity = await github.identify(proof)
    assert identity.email is None
    assert identity.email_verified is False


async def test_github_the_public_email_of_the_profile_is_not_trusted(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    gh_idp.user = {**gh_idp.user, "email": "public@example.com"}
    gh_idp.emails = []
    _, proof = await github_proof(gh_idp, github)
    identity = await github.identify(proof)
    assert identity.email is None


async def test_github_without_the_email_scope_asks_no_emails(
    github_server: tuple[LocalGitHub, LoopbackRoutingTransport],
) -> None:
    server, transport = github_server
    provider = GitHub(
        client_id=server.client_id,
        client_secret=server.client_secret,
        scopes=("read:user",),
        transport=transport,
    )
    _, proof = await github_proof(server, provider)
    identity = await provider.identify(proof)
    assert identity.email is None
    assert [r.path for r in server.api_requests] == ["/user"]


async def test_github_a_code_works_once(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    _, proof = await github_proof(gh_idp, github)
    await github.identify(proof)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "bad_verification_code" in str(caught.value)


async def test_github_a_wrong_verifier_is_refused(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    start, proof = await github_proof(gh_idp, github)
    other = await github.start(GH_REDIRECT)
    wrong = OAuthProof(
        code=proof.code,
        redirect_uri=GH_REDIRECT,
        nonce=start.nonce,
        code_verifier=other.code_verifier,
    )
    with pytest.raises(OAuthError) as caught:
        await github.identify(wrong)
    assert caught.value.beanie_code == "provider_error"
    assert "bad_verification_code" in str(caught.value)


async def test_github_an_error_answer_is_a_provider_error(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    gh_idp.token_error = "bad_verification_code"
    _, proof = await github_proof(gh_idp, github)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "bad_verification_code" in str(caught.value)


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_github_an_api_error_is_a_provider_error(
    gh_idp: LocalGitHub, github: GitHub, status: int
) -> None:
    gh_idp.api_status = status
    _, proof = await github_proof(gh_idp, github)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert f"HTTP {status}" in str(caught.value)


async def test_github_a_user_without_a_numeric_id_is_refused(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    gh_idp.user = {"login": "ann"}
    _, proof = await github_proof(gh_idp, github)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "id" in str(caught.value)


async def test_github_a_token_answer_without_an_access_token(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.host == "github.com":
            return LocalResponse.json_body({"token_type": "bearer"})
        return None

    gh_idp.response_override = override
    _, proof = await github_proof(gh_idp, github)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "no access_token" in str(caught.value)


async def test_github_an_api_that_cannot_be_reached(
    github_server: tuple[LocalGitHub, LoopbackRoutingTransport],
) -> None:
    server, routing = github_server
    port = closed_port()

    class SplitHostTransport(httpx2.AsyncBaseTransport):
        def __init__(self, dead: httpx2.AsyncHTTPTransport) -> None:
            self._dead = dead

        async def handle_async_request(
            self, request: httpx2.Request
        ) -> httpx2.Response:
            if request.url.host == "api.github.com":
                dead_url = request.url.copy_with(
                    scheme="https", host=LOCALHOST, port=port
                )
                return await self._dead.handle_async_request(
                    httpx2.Request(
                        request.method,
                        dead_url,
                        headers=request.headers,
                        content=request.content,
                    )
                )
            return await routing.handle_async_request(request)

    async with httpx2.AsyncHTTPTransport(trust_env=False) as dead_transport:
        provider = GitHub(
            client_id=server.client_id,
            client_secret=server.client_secret,
            transport=SplitHostTransport(dead_transport),
        )
        _, proof = await github_proof(server, provider)
        with pytest.raises(OAuthError) as caught:
            await provider.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "GET /user failed" in str(caught.value)


async def test_github_an_api_answer_that_is_not_json(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.host == "api.github.com":
            return LocalResponse(status=200, body=b"<html>oops</html>")
        return None

    gh_idp.response_override = override
    _, proof = await github_proof(gh_idp, github)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "is not JSON" in str(caught.value)


async def test_github_an_email_list_that_is_no_list(
    gh_idp: LocalGitHub, github: GitHub
) -> None:
    gh_idp.emails = {"message": "not a list"}
    _, proof = await github_proof(gh_idp, github)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "not a list" in str(caught.value)


def test_github_provider_needs_client_id_and_secret() -> None:
    with pytest.raises(OAuthSetupError, match="client_id and client_sec"):
        GitHub(client_id="", client_secret="s")
    with pytest.raises(OAuthSetupError, match="client_id and client_sec"):
        GitHub(client_id="c", client_secret="")


def test_github_extra_params_cannot_replace_the_security_fields() -> None:
    with pytest.raises(OAuthSetupError, match="code_challenge"):
        GitHub(
            client_id="a",
            client_secret="b",
            extra_params={"code_challenge": "x"},
        )


def test_github_the_secret_is_not_in_the_repr() -> None:
    assert "b-secret" not in repr(
        GitHub(client_id="a", client_secret="b-secret")
    )


@pytest.mark.parametrize(
    "body, content_type",
    [
        pytest.param(b"not json", "application/json", id="invalid-json"),
        pytest.param(b"[]", "application/json", id="json-array"),
        pytest.param(b'"ok"', "application/json", id="json-string"),
        pytest.param(b"<html>proxy error</html>", "text/html", id="html-body"),
        pytest.param(
            b'{"access_token": "tok", "expires_in": "soon"}',
            "application/json",
            id="non-integer-expires-in",
        ),
    ],
)
async def test_github_malformed_token_response_raises_oauth_error_with_hint(
    gh_idp: LocalGitHub,
    github: GitHub,
    body: bytes,
    content_type: str,
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/login/oauth/access_token":
            return LocalResponse(
                status=200,
                body=body,
                headers={"Content-Type": content_type},
            )
        return None

    gh_idp.response_override = override
    _, proof = await github_proof(gh_idp, github)
    with pytest.raises(OAuthError) as caught:
        await github.identify(proof)
    assert caught.value.beanie_code == "provider_error"
    assert "GitHub must return a JSON object with valid token fields" in str(
        caught.value
    )
    assert caught.value.beanie_hint is not None
    assert "client id" in caught.value.beanie_hint
    assert "proxy" in caught.value.beanie_hint

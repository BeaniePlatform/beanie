"""SSO conformance contract: ID token validation, RFC 8725 algorithm/key safety, size bounds, and proxy handling."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import pytest
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey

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
from beanie.auth.oauth import OIDC, OAuthProof, OAuthService
from beanie.exceptions import OAuthError
from tests.support.auth_providers import TLS_HOST, MovableClock, b64
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LocalRequest,
    LocalResponse,
    LoopbackRoutingTransport,
    code_challenge,
    serve_local_tls,
    serve_oidc,
)
from tests.support.servers import FREE_PORT, LOCALHOST

pytestmark = pytest.mark.contract

REDIRECT = "https://app.example.test/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
BASE_URL = "https://app.example.test"
SECRET = "k" * 40


class ConformanceUser(User):
    pass


class ConformanceIdentifier(Identifier):
    pass


class ConformanceToken(Token):
    pass


class ConformanceSocial(SocialAccount):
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


def tamper_json(
    idp: LocalOIDC,
    path: str,
    change: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> None:
    """Mutate the JSON response of `idp` on `path` without replacing its transport."""

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path != path:
            return None
        idp.response_override = None
        try:
            response = idp.handle(request)
        finally:
            idp.response_override = override
        body = json.loads(response.body)
        replaced = change(body)
        return LocalResponse.json_body(
            body if replaced is None else replaced, status=response.status
        )

    idp.response_override = override


async def attempt(idp: LocalOIDC, provider: OIDC, **claims: Any) -> Any:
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


async def refused(
    idp: LocalOIDC, provider: OIDC, reason: str, **claims: Any
) -> None:
    with pytest.raises(OAuthError) as caught:
        await attempt(idp, provider, **claims)
    assert caught.value.beanie_code == "provider_error"
    assert reason in str(caught.value), str(caught.value)


# -- time claims ---------------------------------------------------------------


async def test_a_token_that_is_not_valid_yet_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"nbf": int(time.time()) + 3600}
    await refused(idp, provider, "not yet valid")


async def test_a_token_a_few_seconds_early_is_fine(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"nbf": int(time.time()) + 20}
    assert (await attempt(idp, provider)).subject == "u-1"


@pytest.mark.parametrize(
    "ago, accepted",
    [(20, True), (50, True), (200, False), (7200, False)],
)
async def test_the_leeway_of_the_expiry_is_a_minute(
    idp: LocalOIDC, provider: OIDC, ago: int, accepted: bool
) -> None:
    idp.id_token_overrides = {"exp": int(time.time()) - ago}
    if accepted:
        assert (await attempt(idp, provider)).subject == "u-1"
    else:
        await refused(idp, provider, "expired")


async def test_a_token_issued_in_the_far_future_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {
        "iat": int(time.time()) + 86400,
        "exp": int(time.time()) + 90000,
    }
    await refused(idp, provider, "issued in the future")


@pytest.mark.parametrize(
    "value, reason",
    [
        ("soon", "NumericDate"),
        (None, "Missing claim"),
        ([], "NumericDate"),
        ({}, "NumericDate"),
        (True, "NumericDate"),
        ("1700000000", "NumericDate"),
    ],
)
async def test_a_time_claim_of_a_wrong_type_is_refused(
    idp: LocalOIDC, provider: OIDC, value: Any, reason: str
) -> None:
    idp.id_token_overrides = {"exp": value}
    await refused(idp, provider, reason)


# -- token shape ---------------------------------------------------------------


@pytest.mark.parametrize(
    "text, reason",
    [
        ("x", "three parts with a JSON object header"),
        ("a.b", "three parts with a JSON object header"),
        ("a.b.c.d", "three parts with a JSON object header"),
        ("....", "three parts with a JSON object header"),
        (
            ".".join(["e30", "e30", ""]),
            "three parts with a JSON object header",
        ),
        (
            ".".join(
                [
                    b64({"alg": "RSA-OAEP", "enc": "A128GCM"}),
                    "a",
                    "b",
                    "c",
                    "d",
                ]
            ),
            "three parts with a JSON object header",
        ),
        ("é.é.é", "three parts with a JSON object header"),
        ("Bearer abc.def.ghi", "three parts with a JSON object header"),
    ],
)
async def test_a_token_that_is_not_a_signed_jwt_is_refused(
    idp: LocalOIDC, provider: OIDC, text: str, reason: str
) -> None:
    idp.forged_id_token = text
    await refused(idp, provider, reason)


async def test_a_token_with_a_header_that_is_not_json_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.forged_id_token = ".".join(
        [b64(b"{not json"), b64({"sub": "x"}), "AAAA"]
    )
    await refused(idp, provider, "three parts with a JSON object header")


async def test_a_token_claim_set_that_is_not_an_object_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    header = {"alg": "RS256", "kid": idp.kid}
    idp.forged_id_token = ".".join(
        [b64(header), b64(json.dumps(["sub", "u-1"]).encode()), "AAAA"]
    )
    await refused(idp, provider, "bad_signature")


# -- algorithms and keys -------------------------------------------------------


def _hs256_token(idp: LocalOIDC, nonce: str, key: str) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": idp.client_id,
        "sub": "u-1",
        "iat": now,
        "exp": now + 600,
        "nonce": nonce,
    }
    return jwt.encode(
        {"alg": "HS256", "kid": idp.kid},
        claims,
        OctKey.import_key(key),
        algorithms=["HS256"],
    )


@pytest.mark.parametrize(
    "offered",
    [["HS256"], ["HS256", "RS256"], ["none", "RS256"], ["HS512"]],
)
async def test_a_token_signed_with_the_client_secret_is_refused(
    idp: LocalOIDC, provider: OIDC, offered: list[str]
) -> None:
    def change(document: dict[str, Any]) -> None:
        document["id_token_signing_alg_values_supported"] = offered

    tamper_json(idp, "/.well-known/openid-configuration", change)
    start = await provider.start(REDIRECT)
    code = idp.authorize(redirect_uri=REDIRECT, nonce=start.nonce)
    idp.forged_id_token = _hs256_token(idp, start.nonce, idp.client_secret * 2)
    with pytest.raises(OAuthError) as caught:
        await provider.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        )
    assert caught.value.beanie_code == "provider_error"
    assert "the algorithm is not accepted" in str(caught.value), str(
        caught.value
    )


@pytest.mark.parametrize("offered", [["HS256"], ["HS256", "RS256"]])
async def test_a_provider_that_offers_hs256_and_an_oct_key_of_that_kid_gets_nothing(
    idp: LocalOIDC, provider: OIDC, offered: list[str]
) -> None:
    secret = idp.client_secret * 2

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/.well-known/openid-configuration":
            doc = idp.discovery()
            doc["id_token_signing_alg_values_supported"] = offered
            return LocalResponse.json_body(doc)
        if request.path == "/jwks":
            return LocalResponse.json_body(
                {
                    "keys": [
                        {
                            "kty": "oct",
                            "kid": idp.kid,
                            "k": b64(secret.encode()),
                        }
                    ]
                }
            )
        return None

    idp.response_override = override
    start = await provider.start(REDIRECT)
    code = idp.authorize(redirect_uri=REDIRECT, nonce=start.nonce)
    idp.forged_id_token = _hs256_token(idp, start.nonce, secret)
    with pytest.raises(OAuthError) as caught:
        await provider.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        )
    assert caught.value.beanie_code == "provider_error"
    assert "the algorithm is not accepted" in str(caught.value), str(
        caught.value
    )


async def test_a_token_with_a_kid_nobody_published_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.kid = "key-that-was-never-published"
    await refused(idp, provider, "No key for kid")


async def test_a_token_without_a_kid_is_checked_against_the_one_key(
    idp: LocalOIDC, provider: OIDC
) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(redirect_uri=REDIRECT, nonce=start.nonce)
    now = int(time.time())
    idp.forged_id_token = jwt.encode(
        {"alg": "RS256"},
        {
            "iss": ISSUER,
            "aud": idp.client_id,
            "sub": "u-1",
            "iat": now,
            "exp": now + 60,
            "nonce": start.nonce,
        },
        idp.signing_key or idp.key,
    )
    identity = await provider.identify(
        OAuthProof(
            code=code,
            redirect_uri=REDIRECT,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )
    assert identity.subject == "u-1"


# -- claims validation ---------------------------------------------------------


@pytest.mark.parametrize(
    "claim, verified",
    [
        (True, True),
        ("true", True),
        (False, False),
        ("false", False),
        ("True", False),
        ("TRUE", False),
        ("yes", False),
        (1, False),
        ("1", False),
        (None, False),
        ([], False),
        ({}, False),
    ],
)
async def test_only_a_clear_yes_makes_an_email_verified(
    idp: LocalOIDC, provider: OIDC, claim: Any, verified: bool
) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(
        redirect_uri=REDIRECT, nonce=start.nonce, email_verified=claim
    )
    identity = await provider.identify(
        OAuthProof(
            code=code,
            redirect_uri=REDIRECT,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )
    assert identity.email == "ann@example.com"
    assert identity.email_verified is verified


@pytest.mark.parametrize("email", [123, ["a@b.example"], {"a": "b"}, True])
async def test_an_email_claim_that_is_not_text_is_no_email(
    idp: LocalOIDC, provider: OIDC, email: Any
) -> None:
    idp.id_token_overrides = {"email": email, "email_verified": True}
    identity = await attempt(idp, provider, email=None)
    assert identity.email is None
    assert identity.email_verified is False


@pytest.mark.parametrize(
    "sub, reason",
    [
        (123, "StringOrURI"),
        (["u-1"], "StringOrURI"),
        ({"a": 1}, "StringOrURI"),
        (True, "StringOrURI"),
        (None, "Missing claim"),
    ],
)
async def test_a_subject_that_is_not_text_is_refused(
    idp: LocalOIDC, provider: OIDC, sub: Any, reason: str
) -> None:
    idp.id_token_overrides = {"sub": sub}
    await refused(idp, provider, reason)


async def test_subjects_that_differ_by_case_are_two_people(
    idp: LocalOIDC, provider: OIDC
) -> None:
    lower = await attempt(idp, provider, sub="user-abc")
    upper = await attempt(idp, provider, sub="USER-ABC")
    assert lower.subject == "user-abc"
    assert upper.subject == "USER-ABC"


@pytest.mark.parametrize("value", [123, ["a.b.c"], {"a": "b"}, None, True])
async def test_an_id_token_that_is_not_text_is_refused(
    idp: LocalOIDC, provider: OIDC, value: Any
) -> None:
    def change(body: dict[str, Any]) -> None:
        body["id_token"] = value

    tamper_json(idp, "/token", change)
    await refused(idp, provider, "no id_token")


async def test_subjects_that_differ_by_case_are_two_accounts(
    idp: LocalOIDC, provider: OIDC
) -> None:
    clock = MovableClock()
    async with init(
        ConformanceUser,
        ConformanceIdentifier,
        ConformanceToken,
        ConformanceSocial,
    ):
        auth = Auth(
            user_model=ConformanceUser,
            identifier_model=ConformanceIdentifier,
            token_model=ConformanceToken,
            hasher=PasswordHasher(scrypt_n=2**12),
            identifiers=[Identifiers.email()],
            clock=clock,
            secrets=Secrets(current=SECRET),
            tokens=TokenSettings(policies={"web": Session()}),
            social=SocialSettings(
                social_model=ConformanceSocial,
                authenticators=[provider],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
            mfa=MFARealm.disabled(),
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        async def round_trip(**claims: Any) -> Any:
            begun = await svc.begin("fake", next_url=None)
            query = parse_qs(urlparse(begun.url).query)
            code = idp.authorize(
                redirect_uri=REDIRECT,
                nonce=query["nonce"][0],
                code_challenge=query["code_challenge"][0],
                **claims,
            )
            return await svc.finish(
                "fake",
                {"code": code, "state": query["state"][0]},
                begun.cookie,
            )

        one = await round_trip(sub="abc-1", email="one@example.com")
        two = await round_trip(sub="ABC-1", email="two@example.com")
        assert one.user.id != two.user.id
        assert await ConformanceUser.count() == 2


@pytest.mark.parametrize(
    "iss, reason",
    [
        (ISSUER + "/", "Invalid claim: 'iss'"),
        (ISSUER.upper(), "Invalid claim: 'iss'"),
        (ISSUER + " ", "Invalid claim: 'iss'"),
        ("http://idp.example.test", "Invalid claim: 'iss'"),
        ([ISSUER], "StringOrURI"),
    ],
)
async def test_the_issuer_must_be_the_exact_text_of_the_discovery(
    idp: LocalOIDC, provider: OIDC, iss: Any, reason: str
) -> None:
    idp.id_token_overrides = {"iss": iss}
    await refused(idp, provider, reason)


@pytest.mark.parametrize(
    "aud, reason",
    [
        (["other"], "Invalid claim: 'aud'"),
        ("client-1 ", "Invalid claim: 'aud'"),
        ("CLIENT-1", "Invalid claim: 'aud'"),
        (["client-1", "other"], "several audiences and a wrong azp"),
    ],
)
async def test_the_audience_must_be_this_client_exactly(
    idp: LocalOIDC, provider: OIDC, aud: Any, reason: str
) -> None:
    idp.id_token_overrides = {"aud": aud}
    await refused(idp, provider, reason)


async def test_a_list_of_audiences_is_fine_when_the_azp_is_us(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"aud": ["client-1", "other"], "azp": "client-1"}
    assert (await attempt(idp, provider)).subject == "u-1"


async def test_a_list_of_audiences_with_another_azp_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"aud": ["client-1", "other"], "azp": "other"}
    await refused(idp, provider, "wrong azp")


@pytest.mark.parametrize(
    "sub, reason",
    [("", "Invalid claim: 'sub'"), ("x" * 256, "the sub claim is not valid")],
)
async def test_the_subject_has_a_length_between_one_and_255(
    idp: LocalOIDC, provider: OIDC, sub: str, reason: str
) -> None:
    idp.id_token_overrides = {"sub": sub}
    await refused(idp, provider, reason)


async def test_a_subject_of_255_characters_is_fine(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"sub": "x" * 255}
    assert len((await attempt(idp, provider)).subject) == 255


async def test_the_subject_is_counted_in_bytes_not_in_characters(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.id_token_overrides = {"sub": "\u00e9" * 200}
    await refused(idp, provider, "the sub claim is not valid")


@pytest.mark.parametrize(
    "nonce, reason",
    [("x", "Invalid claim: 'nonce'"), (["n"], "Invalid claim: 'nonce'")],
)
async def test_the_nonce_must_be_the_one_of_this_login(
    idp: LocalOIDC, provider: OIDC, nonce: Any, reason: str
) -> None:
    idp.id_token_overrides = {"nonce": nonce}
    await refused(idp, provider, reason)


async def test_a_token_with_no_nonce_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.drop_id_token_claims = ("nonce",)
    await refused(idp, provider, "Missing claim: 'nonce'")


def _signed(idp: LocalOIDC, nonce: str, **header: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": idp.client_id,
        "sub": "u-1",
        "iat": now,
        "exp": now + 600,
        "nonce": nonce,
    }
    head = {"alg": "RS256", "kid": idp.kid, **header}
    return ".".join([b64(head), b64(claims), b64(b"x" * 256)])


@pytest.mark.parametrize(
    "header, reason",
    [
        ({"alg": "rs256"}, "the algorithm is not accepted"),
        ({"alg": "RS256 "}, "the algorithm is not accepted"),
        ({"alg": "none"}, "the algorithm is not accepted"),
        ({"alg": "HS256"}, "the algorithm is not accepted"),
        ({"alg": "RS512"}, "the algorithm is not accepted"),
        ({"crit": ["exp"], "exp": 1}, "needs an extension we do not know"),
        ({"zip": "DEF"}, "unsupported_header"),
        ({"kid": 1}, "invalid_header_value"),
        ({"kid": ["key-1"]}, "invalid_header_value"),
    ],
)
async def test_a_header_that_is_not_plain_is_refused(
    idp: LocalOIDC, provider: OIDC, header: dict[str, Any], reason: str
) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(redirect_uri=REDIRECT, nonce=start.nonce)
    idp.forged_id_token = _signed(idp, start.nonce, **header)
    with pytest.raises(OAuthError) as caught:
        await provider.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        )
    assert caught.value.beanie_code == "provider_error"
    assert reason in str(caught.value), str(caught.value)


@pytest.mark.parametrize(
    "signature, reason",
    [
        ("", "three parts with a JSON object header"),
        (b64(b"x" * 256), "bad_signature"),
    ],
)
async def test_an_empty_or_foreign_signature_is_refused(
    idp: LocalOIDC, provider: OIDC, signature: str, reason: str
) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(redirect_uri=REDIRECT, nonce=start.nonce)
    token = _signed(idp, start.nonce)
    idp.forged_id_token = token.rsplit(".", 1)[0] + "." + signature
    with pytest.raises(OAuthError) as caught:
        await provider.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        )
    assert caught.value.beanie_code == "provider_error"
    assert reason in str(caught.value), str(caught.value)


@pytest.mark.parametrize(
    "header",
    [
        {"jwk": {"kty": "RSA", "n": "AQAB", "e": "AQAB"}},
        {"jku": "https://evil.example/jwks"},
        {"x5u": "https://evil.example/cert"},
    ],
)
async def test_a_key_named_in_the_token_is_never_used(
    idp: LocalOIDC, provider: OIDC, header: dict[str, Any]
) -> None:
    start = await provider.start(REDIRECT)
    code = idp.authorize(redirect_uri=REDIRECT, nonce=start.nonce)
    idp.forged_id_token = _signed(idp, start.nonce, **header)
    with pytest.raises(OAuthError) as caught:
        await provider.identify(
            OAuthProof(
                code=code,
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
        )
    assert caught.value.beanie_code == "provider_error"
    assert "a key from a token is never used" in str(caught.value), str(
        caught.value
    )


async def test_two_keys_with_one_kid_do_not_give_a_login(
    idp: LocalOIDC, provider: OIDC
) -> None:
    other = RSAKey.generate_key(2048, {"kid": idp.kid})

    def key_set(body: dict[str, Any]) -> dict[str, Any]:
        return {
            "keys": [
                other.as_dict(private=False),
                idp.key.as_dict(private=False),
            ]
        }

    tamper_json(idp, "/jwks", key_set)
    with pytest.raises(OAuthError) as caught:
        await attempt(idp, provider)
    assert caught.value.beanie_code == "provider_error"
    assert (
        "signature" in str(caught.value).lower()
        or "key" in str(caught.value).lower()
    )


# -- response size limits and error formatting ---------------------------------


async def test_a_token_answer_that_is_too_big_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    def change(body: dict[str, Any]) -> None:
        body["padding"] = "x" * 1_200_000

    tamper_json(idp, "/token", change)
    await refused(idp, provider, "too big")


async def test_a_token_error_still_has_its_code_and_the_secret_is_not_in_it(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.token_error = "invalid_grant"
    with pytest.raises(OAuthError) as caught:
        await attempt(idp, provider)
    assert caught.value.beanie_code == "provider_error"
    assert idp.client_secret not in str(caught.value)


async def test_the_secret_is_form_encoded_in_basic_authentication(
    tmp_path: Path,
) -> None:
    server = LocalOIDC(
        client_id="client:1/a+b",
        client_secret="s3cr3t+/=%7E :",
        auth_methods=("client_secret_basic",),
    )
    async with serve_oidc(tmp_path, server) as (_, transport):
        custom = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=server.client_id,
            client_secret=server.client_secret,
            transport=transport,
        )
        await attempt(server, custom)
    encoded_id = quote_plus(server.client_id)
    encoded_secret = quote_plus(server.client_secret)
    expected = base64.b64encode(
        f"{encoded_id}:{encoded_secret}".encode("ascii")
    ).decode("ascii")
    assert [h["authorization"] for h in server.token_headers] == [
        f"Basic {expected}"
    ]


async def test_the_error_code_of_the_provider_is_in_the_message(
    idp: LocalOIDC, provider: OIDC
) -> None:
    idp.token_error = "invalid_grant"
    with pytest.raises(OAuthError) as caught:
        await attempt(idp, provider)
    assert caught.value.beanie_code == "provider_error"
    assert "invalid_grant" in str(caught.value)
    assert "400" in str(caught.value)


@pytest.mark.parametrize(
    "answer",
    [
        {"error": "invalid_client", "error_description": "secret abc-SECRET"},
        {"error": "x" * 500},
        {"error": ["list"]},
        {"error": "bad code!<script>"},
    ],
)
async def test_only_a_short_error_code_is_taken_from_the_answer(
    idp: LocalOIDC, provider: OIDC, answer: dict[str, Any]
) -> None:
    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/token":
            return LocalResponse.json_body(answer, status=400)
        return None

    idp.response_override = override
    with pytest.raises(OAuthError) as caught:
        await attempt(idp, provider)
    assert caught.value.beanie_code == "provider_error"
    text = str(caught.value)
    assert "SECRET" not in text
    assert "script" not in text
    assert len(text) < 300


async def test_a_big_error_body_is_not_read_whole(
    idp: LocalOIDC, provider: OIDC
) -> None:
    sent: list[int] = []

    def big_chunks() -> Iterator[bytes]:
        for _ in range(200):
            sent.append(1)
            yield b"x" * 10_000

    def override(request: LocalRequest) -> LocalResponse | None:
        if request.path == "/token":
            return LocalResponse(status=400, chunks=big_chunks())
        return None

    idp.response_override = override
    with pytest.raises(OAuthError) as caught:
        await attempt(idp, provider)
    assert caught.value.beanie_code == "provider_error"
    assert "HTTP 400" in str(caught.value)
    assert len(sent) < 20


# -- corporate HTTPS_PROXY and NO_PROXY ----------------------------------------


@asynccontextmanager
async def _tunnel_proxy() -> AsyncIterator[tuple[str, list[str]]]:
    """Local HTTP CONNECT proxy that records every target and tunnels loopback."""
    targets: list[str] = []

    async def pipe(
        src: asyncio.StreamReader, dst: asyncio.StreamWriter
    ) -> None:
        with suppress(ConnectionError, asyncio.CancelledError):
            while chunk := await src.read(65536):
                dst.write(chunk)
                await dst.drain()
        with suppress(ConnectionError):
            dst.write_eof()

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        with suppress(
            ConnectionError, asyncio.IncompleteReadError, TimeoutError
        ):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                target = head.split()[1].decode("ascii")
                targets.append(target)
                host, _, port_text = target.partition(":")
                (
                    upstream_reader,
                    upstream_writer,
                ) = await asyncio.open_connection(host, int(port_text))
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(
                    pipe(reader, upstream_writer),
                    pipe(upstream_reader, writer),
                )
            finally:
                if upstream_writer is not None:
                    upstream_writer.close()
                writer.close()

    async with await asyncio.start_server(
        handle, LOCALHOST, FREE_PORT
    ) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"http://{LOCALHOST}:{port}", targets


async def test_the_requests_go_through_the_proxy_of_the_environment(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Discovery, JWKS, and token requests all honour HTTPS_PROXY when no custom transport is given."""
    server = LocalOIDC()

    def handle(request: LocalRequest) -> LocalResponse:
        return server.handle(request)

    async with (
        serve_local_tls(tmp_path, handle) as (base, port, ca_pem, _),
        _tunnel_proxy() as (proxy_url, targets),
    ):
        server.issuer = base
        ca_file = tmp_path / "proxy-ca.pem"
        ca_file.write_bytes(ca_pem)
        monkeypatch.setenv("HTTPS_PROXY", proxy_url)
        monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)

        proxied = OIDC(
            "fake",
            discovery_url=f"{base}/.well-known/openid-configuration",
            client_id=server.client_id,
            client_secret=server.client_secret,
        )
        identity = await attempt(server, proxied)
        assert identity.subject == "u-1"
    assert targets == [f"{TLS_HOST}:{port}"] * 3


async def test_no_proxy_of_the_environment_is_honoured_too(
    tmp_path: Path, monkeypatch: Any
) -> None:
    server = LocalOIDC()

    def handle(request: LocalRequest) -> LocalResponse:
        return server.handle(request)

    async with (
        serve_local_tls(tmp_path, handle) as (base, _port, ca_pem, _),
        _tunnel_proxy() as (proxy_url, targets),
    ):
        server.issuer = base
        ca_file = tmp_path / "noproxy-ca.pem"
        ca_file.write_bytes(ca_pem)
        monkeypatch.setenv("HTTPS_PROXY", proxy_url)
        monkeypatch.setenv("NO_PROXY", f"{TLS_HOST},{LOCALHOST}")
        monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))

        direct = OIDC(
            "fake",
            discovery_url=f"{base}/.well-known/openid-configuration",
            client_id=server.client_id,
            client_secret=server.client_secret,
        )
        identity = await attempt(server, direct)
        assert identity.subject == "u-1"
    assert targets == []

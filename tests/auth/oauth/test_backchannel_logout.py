"""OpenID Connect Back-Channel Logout 1.0 token validation contract."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey

from beanie.auth.oauth import OIDC, PROVIDER_ERROR, LogoutRequest
from beanie.exceptions import OAuthError
from tests.support.auth_providers import b64
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.contract

EVENT = "http://schemas.openid.net/event/backchannel-logout"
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


def claims(**more: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": "client-1",
        "iat": now,
        "exp": now + 120,
        "jti": "jti-1",
        "sub": "u-1",
        "sid": "sid-1",
        "events": {EVENT: {}},
    }
    base.update(more)
    return {key: value for key, value in base.items() if value is not None}


def sign(
    idp: LocalOIDC, body: dict[str, Any], key: Any = None, **header: Any
) -> str:
    head = {"alg": "RS256", "kid": idp.kid, **header}
    return jwt.encode(head, body, key or idp.key)


async def read(
    idp: LocalOIDC, provider: OIDC, body: dict[str, Any], **kw: Any
) -> LogoutRequest:
    return await provider.logout_request(sign(idp, body, **kw))


async def assert_refused(coro: Any, reason: str) -> OAuthError:
    with pytest.raises(OAuthError) as caught:
        await coro
    assert caught.value.beanie_code == PROVIDER_ERROR
    assert reason.lower() in str(caught.value).lower(), str(caught.value)
    return caught.value


async def test_a_good_token_names_the_person_and_the_session(
    idp: LocalOIDC, provider: OIDC
) -> None:
    found = await read(idp, provider, claims())
    assert (found.subject, found.sid, found.jti) == ("u-1", "sid-1", "jti-1")
    assert found.expires_at == pytest.approx(time.time() + 120, abs=5)


@pytest.mark.parametrize(
    "without, subject, sid",
    [
        ("sid", "u-1", None),
        ("sub", None, "sid-1"),
    ],
)
async def test_sub_alone_or_sid_alone_is_enough(
    idp: LocalOIDC,
    provider: OIDC,
    without: str,
    subject: str | None,
    sid: str | None,
) -> None:
    found = await read(idp, provider, claims(**{without: None}))
    assert (found.subject, found.sid) == (subject, sid)


async def test_a_token_with_neither_sub_nor_sid_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    await assert_refused(
        read(idp, provider, claims(sub=None, sid=None)), "sub or sid"
    )


@pytest.mark.parametrize("name", ["sub", "sid"])
@pytest.mark.parametrize("value", ["", 7, ["a"], {"a": 1}, "x" * 300])
async def test_a_sub_or_sid_of_a_wrong_shape_is_refused(
    idp: LocalOIDC, provider: OIDC, name: str, value: Any
) -> None:
    await assert_refused(read(idp, provider, claims(**{name: value})), name)


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"iss": "https://other.example.test"}, "iss"),
        ({"aud": "another-client"}, "aud"),
        ({"aud": ["another-client"]}, "aud"),
        (
            {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 3700},
            "expired",
        ),
        ({"iat": None}, "iat"),
        ({"exp": None}, "exp"),
        ({"jti": None}, "jti"),
        (
            {"iat": int(time.time()) + 3600, "exp": int(time.time()) + 3700},
            "future",
        ),
    ],
)
async def test_the_ordinary_claims_are_checked(
    idp: LocalOIDC,
    provider: OIDC,
    change: dict[str, Any],
    reason: str,
) -> None:
    await assert_refused(read(idp, provider, claims(**change)), reason)


async def test_an_audience_list_that_holds_us_is_good(
    idp: LocalOIDC, provider: OIDC
) -> None:
    body = claims(aud=["client-1", "other"], azp="client-1")
    assert (await read(idp, provider, body)).subject == "u-1"


async def test_an_empty_jti_is_refused(idp: LocalOIDC, provider: OIDC) -> None:
    await assert_refused(read(idp, provider, claims(jti="")), "jti")


async def test_a_token_with_a_nonce_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    await assert_refused(read(idp, provider, claims(nonce="n-1")), "nonce")


@pytest.mark.parametrize(
    "events",
    [
        None,
        {},
        {"http://schemas.openid.net/event/other": {}},
        {EVENT: "yes"},
        {EVENT: None},
        [EVENT],
        EVENT,
    ],
)
async def test_the_logout_event_must_be_there_as_an_object(
    idp: LocalOIDC, provider: OIDC, events: Any
) -> None:
    await assert_refused(read(idp, provider, claims(events=events)), "events")


async def test_an_id_token_is_not_a_logout_token(
    idp: LocalOIDC, provider: OIDC
) -> None:
    now = int(time.time())
    id_token = {
        "iss": ISSUER,
        "aud": "client-1",
        "iat": now,
        "exp": now + 3600,
        "sub": "u-1",
        "nonce": "n-1",
    }
    await assert_refused(read(idp, provider, id_token), "jti")


async def test_a_token_signed_by_another_key_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    other = RSAKey.generate_key(2048, {"kid": idp.kid})
    await assert_refused(
        provider.logout_request(sign(idp, claims(), other)), "signature"
    )


async def test_an_unknown_key_id_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    await assert_refused(
        read(idp, provider, claims(), kid="no-such-key"), "no key for kid"
    )


async def test_the_algorithm_none_is_refused(provider: OIDC) -> None:
    empty_sig = f"{b64({'alg': 'none'})}.{b64(claims())}."
    await assert_refused(
        provider.logout_request(empty_sig),
        "three parts with a json object header",
    )
    with_sig = f"{b64({'alg': 'none'})}.{b64(claims())}.AAAA"
    await assert_refused(
        provider.logout_request(with_sig), "algorithm is not accepted"
    )


async def test_hs256_with_a_known_value_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    secret = OctKey.import_key(idp.client_secret * 3)
    token = jwt.encode(
        {"alg": "HS256", "kid": idp.kid},
        claims(),
        secret,
        algorithms=["HS256"],
    )
    await assert_refused(
        provider.logout_request(token), "algorithm is not accepted"
    )


@pytest.mark.parametrize("text", ["", "abc", "a.b.c", "a" * 100])
async def test_text_that_is_not_a_token_is_refused(
    provider: OIDC, text: str
) -> None:
    await assert_refused(
        provider.logout_request(text), "three parts with a json object header"
    )


async def test_a_token_that_is_too_big_is_refused(
    idp: LocalOIDC, provider: OIDC
) -> None:
    await assert_refused(
        provider.logout_request(sign(idp, claims(padding="x" * 20000))), "big"
    )

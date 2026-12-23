"""Shared JWT claims and header policy across ExternalJWTStrategy, OIDC.identify, and OIDC.logout_request."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from joserfc import jws
from joserfc.jwk import RSAKey

from beanie.auth import (
    Auth,
    Credential,
    Identifier,
    Identifiers,
    MFARealm,
    ProviderIdentity,
    RequestInfo,
    SocialAccount,
    SocialSettings,
    Token,
    User,
)
from beanie.exceptions import OAuthError
from tests.support.auth_providers import (
    EXTERNAL_PROVIDER,
    HUGE_TIME,
    MISSING,
    OIDC_NONCE,
    OidcProviderPair,
    b64,
    served_oidc_pair,
)
from tests.support.database import init

pytestmark = pytest.mark.contract

DEEP_JSON = b"[" * 200_000 + b"]" * 200_000


class PolicyUser(User):
    pass


class PolicyIdentifier(Identifier):
    pass


class PolicyToken(Token):
    pass


class PolicySocial(SocialAccount):
    pass


def sign_rs256_bytes(key: RSAKey, header: bytes, payload: bytes) -> str:
    signing = f"{b64(header)}.{b64(payload)}"
    signature = key.raw_value.sign(
        signing.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
    )
    return f"{signing}.{b64(signature)}"


@pytest.fixture
async def policy_auth():
    async with init(PolicyUser, PolicyIdentifier, PolicyToken, PolicySocial):
        auth = Auth(
            user_model=PolicyUser,
            identifier_model=PolicyIdentifier,
            token_model=PolicyToken,
            identifiers=[Identifiers.email()],
            social=SocialSettings(social_model=PolicySocial),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=None
        )
        await auth.link_account(
            user,
            ProviderIdentity(provider=EXTERNAL_PROVIDER, subject="user-1"),
        )
        await auth.link_account(
            user,
            ProviderIdentity(provider=EXTERNAL_PROVIDER, subject="s" * 255),
        )
        yield auth


async def accepted_by_external(
    auth: Auth[PolicyUser], pair: OidcProviderPair, token: str
) -> bool:
    result = await pair.external.identify(
        auth, Credential(value=token, transport="bearer"), RequestInfo()
    )
    return result.principal is not None


async def verdicts(
    auth: Auth[PolicyUser], pair: OidcProviderPair, **changes: Any
) -> dict[str, bool]:
    return {
        "external": await accepted_by_external(
            auth, pair, pair.token(pair.access_claims(), changes)
        ),
        "oidc": await pair.accepted_by_oidc(
            pair.token(pair.id_claims(), changes)
        ),
        "logout": await pair.accepted_by_logout(
            pair.token(pair.logout_claims(), changes)
        ),
    }


def same(accepted: bool) -> dict[str, bool]:
    return {"external": accepted, "oidc": accepted, "logout": accepted}


# -- iss, aud, exp, nbf: one verdict for every caller ----------------------

CLAIM_CASES: dict[str, tuple[dict[str, Any], bool]] = {
    "control": ({}, True),
    "iss-other": ({"iss": "https://evil.example.test"}, False),
    "iss-missing": ({"iss": MISSING}, False),
    "iss-null": ({"iss": None}, False),
    "iss-a-list": ({"iss": ["ISS"]}, False),
    "aud-other": ({"aud": "other-api"}, False),
    "aud-missing": ({"aud": MISSING}, False),
    "aud-empty-text": ({"aud": ""}, False),
    "aud-empty-list": ({"aud": []}, False),
    "aud-a-number": ({"aud": 5}, False),
    "aud-list-with-ours": ({"aud": ["other-api", "my-api"]}, True),
    "aud-list-without-ours": ({"aud": ["other-api", "third-api"]}, False),
    "aud-list-with-a-number": ({"aud": ["other-api", 5, "my-api"]}, False),
    "exp-long-past": ({"exp": 1_000_000_000}, False),
    "exp-just-past": ({"exp": "NOW-120"}, False),
    "exp-in-the-leeway": ({"exp": "NOW-30"}, True),
    "exp-missing": ({"exp": MISSING}, False),
    "exp-null": ({"exp": None}, False),
    "exp-text": ({"exp": "9999999999"}, False),
    "exp-true": ({"exp": True}, False),
    "exp-nan": ({"exp": float("nan")}, False),
    "exp-infinity": ({"exp": float("inf")}, False),
    "exp-minus-infinity": ({"exp": float("-inf")}, False),
    "exp-a-fraction": ({"exp": "NOW+600.5"}, True),
    "nbf-future": ({"nbf": "NOW+3600"}, False),
    "nbf-in-the-leeway": ({"nbf": "NOW+30"}, True),
    "nbf-past": ({"nbf": "NOW-30"}, True),
    "nbf-null": ({"nbf": None}, False),
    "nbf-text": ({"nbf": "soon"}, False),
    "nbf-true": ({"nbf": True}, False),
    "nbf-nan": ({"nbf": float("nan")}, False),
    "nbf-infinity": ({"nbf": float("inf")}, False),
    "nbf-too-big-for-a-float": ({"nbf": HUGE_TIME}, False),
}


def resolved(
    pair: OidcProviderPair, changes: dict[str, Any]
) -> dict[str, Any]:
    now = pair.times()["iat"]
    out: dict[str, Any] = {}
    for name, value in changes.items():
        if value == "ISS":
            value = [pair.base]
        elif isinstance(value, str) and value.startswith("NOW"):
            value = now + float(value[3:])
        out[name] = value
    return out


@pytest.mark.parametrize("name", CLAIM_CASES)
async def test_one_token_is_judged_the_same_by_every_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path, name: str
) -> None:
    changes, accepted = CLAIM_CASES[name]
    async with served_oidc_pair(tmp_path) as pair:
        assert await verdicts(
            policy_auth, pair, **resolved(pair, changes)
        ) == same(accepted)


async def test_a_time_no_float_can_hold_is_a_far_away_time(
    policy_auth: Auth[PolicyUser], tmp_path: Path
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        far = await verdicts(policy_auth, pair, exp=HUGE_TIME)
        assert (far["external"], far["oidc"], far["logout"]) == (
            True,
            True,
            False,
        )
        assert await verdicts(policy_auth, pair, nbf=HUGE_TIME) == same(False)


# -- leeway boundaries -----------------------------------------------------


@pytest.mark.parametrize(
    "exp_offset, accepted",
    [(-61, False), (-60, False), (-59, True)],
    ids=["after-the-leeway", "at-the-end-of-the-leeway", "inside-the-leeway"],
)
async def test_exp_ends_at_the_end_of_the_leeway(
    policy_auth: Auth[PolicyUser],
    tmp_path: Path,
    exp_offset: int,
    accepted: bool,
) -> None:
    now = 1_900_000_000
    async with served_oidc_pair(
        tmp_path, _clock=lambda: datetime.fromtimestamp(now, UTC)
    ) as pair:
        token = pair.token(
            pair.access_claims(), {"exp": now + exp_offset, "iat": now - 900}
        )
        assert await accepted_by_external(policy_auth, pair, token) is accepted


@pytest.mark.parametrize(
    "nbf_offset, accepted",
    [(60, True), (61, False)],
    ids=["at-the-leeway", "after-the-leeway"],
)
async def test_nbf_begins_at_the_end_of_the_leeway(
    policy_auth: Auth[PolicyUser],
    tmp_path: Path,
    nbf_offset: int,
    accepted: bool,
) -> None:
    now = 1_900_000_000
    async with served_oidc_pair(
        tmp_path, _clock=lambda: datetime.fromtimestamp(now, UTC)
    ) as pair:
        token = pair.token(
            pair.access_claims(),
            {"exp": now + 600, "nbf": now + nbf_offset, "iat": now - 900},
        )
        assert await accepted_by_external(policy_auth, pair, token) is accepted


# -- header policy ---------------------------------------------------------

JWK_HEADER: dict[str, Any] = {"kty": "oct", "k": "AAAA"}
HEADER_CASES: dict[str, tuple[dict[str, Any], bool]] = {
    "control": ({}, True),
    "alg-none": ({"alg": "none"}, False),
    "alg-hs256": ({"alg": "HS256"}, False),
    "alg-not-in-the-list": ({"alg": "PS256"}, False),
    "alg-not-text": ({"alg": ["RS256"]}, False),
    "alg-missing": ({"alg": MISSING}, False),
    "jwk": ({"jwk": JWK_HEADER}, False),
    "jku": ({"jku": "https://evil.example.test/jwks"}, False),
    "x5u": ({"x5u": "https://evil.example.test/cert"}, False),
    "x5c": ({"x5c": ["AAAA"]}, False),
    "crit": ({"crit": ["exp"], "exp": 1}, False),
    "crit-empty": ({"crit": []}, False),
}


@pytest.mark.parametrize("name", HEADER_CASES)
async def test_one_header_is_judged_the_same_by_every_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path, name: str
) -> None:
    changes, accepted = HEADER_CASES[name]
    async with served_oidc_pair(tmp_path) as pair:
        got = {
            "external": await accepted_by_external(
                policy_auth,
                pair,
                pair.token(pair.access_claims(), header=changes),
            ),
            "oidc": await pair.accepted_by_oidc(
                pair.token(pair.id_claims(), header=changes)
            ),
            "logout": await pair.accepted_by_logout(
                pair.token(pair.logout_claims(), header=changes)
            ),
        }
        assert got == same(accepted)


async def test_the_algorithms_are_the_list_of_each_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path
) -> None:
    def ps256(pair: OidcProviderPair, base: dict[str, Any]) -> str:
        return jws.serialize_compact(
            {"alg": "PS256", "kid": "k1", "typ": "at+jwt"},
            json.dumps(base).encode(),
            pair.key,
            algorithms=["PS256"],
        )

    async with served_oidc_pair(
        tmp_path, offered=("RS256", "PS256"), algorithms=("RS256", "PS256")
    ) as pair:
        assert await accepted_by_external(
            policy_auth, pair, ps256(pair, pair.access_claims())
        )
        assert await pair.accepted_by_oidc(ps256(pair, pair.id_claims()))
        assert await pair.accepted_by_logout(ps256(pair, pair.logout_claims()))
    async with served_oidc_pair(tmp_path, offered=("RS256", "PS256")) as pair:
        assert not await accepted_by_external(
            policy_auth, pair, ps256(pair, pair.access_claims())
        )
        assert await pair.accepted_by_oidc(ps256(pair, pair.id_claims()))


# -- malformed or deeply nested JSON ---------------------------------------


def deep_header(pair: OidcProviderPair) -> str:
    header = json.dumps(
        {"alg": "RS256", "kid": "k1", "typ": "at+jwt", "x": 0}
    ).encode()
    deep = header.replace(b'"x": 0', b'"x": ' + DEEP_JSON)
    return sign_rs256_bytes(
        pair.key, deep, json.dumps(pair.access_claims()).encode()
    )


def deep_claims(pair: OidcProviderPair, claims: dict[str, Any]) -> str:
    body = (
        json.dumps({**claims, "x": 0})
        .encode()
        .replace(b'"x": 0', b'"x": ' + DEEP_JSON)
    )
    header = json.dumps({"alg": "RS256", "kid": "k1", "typ": "at+jwt"})
    return sign_rs256_bytes(pair.key, header.encode(), body)


async def test_a_header_nested_too_deep_is_refused_by_every_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        token = deep_header(pair)
        assert await accepted_by_external(policy_auth, pair, token) is False
        assert await pair.accepted_by_oidc(token) is False
        assert await pair.accepted_by_logout(token) is False


async def test_claims_nested_too_deep_are_refused_by_every_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        assert (
            await accepted_by_external(
                policy_auth, pair, deep_claims(pair, pair.access_claims())
            )
            is False
        )
        assert (
            await pair.accepted_by_oidc(deep_claims(pair, pair.id_claims()))
            is False
        )
        assert (
            await pair.accepted_by_logout(
                deep_claims(pair, pair.logout_claims())
            )
            is False
        )


@pytest.mark.parametrize(
    "header",
    [b"[]", b'"RS256"', b"1", b"null", b"\xff\xfe", b"{"],
    ids=["array", "text", "number", "null", "not-utf8", "cut"],
)
async def test_a_header_that_is_no_object_is_refused_by_every_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path, header: bytes
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        token = sign_rs256_bytes(
            pair.key, header, json.dumps(pair.access_claims()).encode()
        )
        assert await accepted_by_external(policy_auth, pair, token) is False
        assert await pair.accepted_by_oidc(token) is False
        assert await pair.accepted_by_logout(token) is False


@pytest.mark.parametrize("payload", [b"[1]", b'"text"', b"null", b"\xff"])
async def test_claims_that_are_no_object_are_refused_by_every_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path, payload: bytes
) -> None:
    header = json.dumps({"alg": "RS256", "kid": "k1", "typ": "at+jwt"})
    async with served_oidc_pair(tmp_path) as pair:
        token = sign_rs256_bytes(pair.key, header.encode(), payload)
        assert await accepted_by_external(policy_auth, pair, token) is False
        assert await pair.accepted_by_oidc(token) is False
        assert await pair.accepted_by_logout(token) is False
        with pytest.raises(
            OAuthError, match="claims are not a JSON object"
        ) as caught:
            await pair.oidc.logout_request(token)
        assert caught.value.beanie_code == "provider_error"
        assert caught.value.beanie_hint


# -- caller-specific rules -------------------------------------------------


async def test_typ_and_kid_belong_to_the_caller(
    policy_auth: Auth[PolicyUser], tmp_path: Path
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        no_typ = {"typ": MISSING}
        no_kid = {"kid": MISSING}
        assert not await accepted_by_external(
            policy_auth, pair, pair.token(pair.access_claims(), header=no_typ)
        )
        assert await pair.accepted_by_oidc(
            pair.token(pair.id_claims(), header=no_typ)
        )
        assert not await accepted_by_external(
            policy_auth, pair, pair.token(pair.access_claims(), header=no_kid)
        )
        assert await pair.accepted_by_oidc(
            pair.token(pair.id_claims(), header=no_kid)
        )


@pytest.mark.parametrize("marker", ["nonce", "at_hash", "c_hash"])
async def test_an_id_token_is_no_access_token(
    policy_auth: Auth[PolicyUser], tmp_path: Path, marker: str
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        token = pair.token(pair.access_claims(), {marker: OIDC_NONCE})
        assert await accepted_by_external(policy_auth, pair, token) is False


@pytest.mark.parametrize(
    "subject, accepted",
    [
        ("s" * 255, True),
        ("s" * 256, False),
        ("", False),
        (MISSING, False),
        (5, False),
        (None, False),
    ],
    ids=["255", "256", "empty", "missing", "number", "null"],
)
async def test_the_subject_of_an_access_token(
    policy_auth: Auth[PolicyUser], tmp_path: Path, subject: Any, accepted: bool
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        token = pair.token(pair.access_claims(), {"sub": subject})
        assert await accepted_by_external(policy_auth, pair, token) is accepted

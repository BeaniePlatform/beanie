"""Own JWT access tokens: symmetric, asymmetric, rotation, interop, and RFC checks."""

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt as pyjwt
import pytest
from joserfc import jws
from joserfc.jwk import ECKey

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BearerTransport,
    Identifier,
    Identifiers,
    IdentifyReason,
    Issued,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    Token,
    TokenLimit,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.keys import ALGORITHMS, KeyRing, SigningKey
from beanie.exceptions import AuthSetupError, JWTSetupError
from tests.support.auth_providers import (
    DEFAULT_ISSUER,
    DEFAULT_START,
    HUGE_TIME,
    b64,
    hs256_token,
    jwt_parts,
    keyed_token,
    keys_jwt_config,
    secret_jwt_config,
    sign_signing_key_raw,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
NOW = int(DEFAULT_START.timestamp())
GOOD_HS256_HEADER = {"alg": "HS256", "typ": "at+jwt"}


class JwtMember(User):
    pass


class JwtIdentifier(Identifier):
    pass


class JwtToken(Token):
    pass


class Clock:
    def __init__(self, start: datetime = DEFAULT_START) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


def make_auth(
    clock: Clock,
    *,
    jwt: JWTConfig | None = None,
    include_opaque: bool = False,
) -> Auth[JwtMember]:
    backends: list[Backend] = [Backend(BearerTransport(), JWTStrategy())]
    if include_opaque:
        backends.append(Backend(BearerTransport(), TokenStrategy()))
    return Auth(
        user_model=JwtMember,
        identifier_model=JwtIdentifier,
        token_model=JwtToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        tokens=TokenSettings(
            jwt=jwt,
            policies={
                "mobile": AccessRefresh(access_format="jwt"),
                "plain": AccessRefresh(),
            },
            backends=backends,
        ),
        mfa=MFARealm.disabled(),
    )


def claims_for(user_id: str, **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "iss": DEFAULT_ISSUER,
        "sub": user_id,
        "aud": "api",
        "exp": NOW + 900,
        "iat": NOW,
        "jti": "jti-own",
        "client_id": "mobile",
    }
    return {**base, **changes}


def sign_for(
    mode: str,
    key: SigningKey | None,
    payload: dict[str, Any],
    header_changes: dict[str, Any] | None = None,
) -> str:
    if mode == "secret":
        header = {**GOOD_HS256_HEADER, **(header_changes or {})}
        return hs256_token(header, payload)
    assert key is not None
    header = {
        "alg": key.alg,
        "typ": "at+jwt",
        "kid": key.kid,
        **(header_changes or {}),
    }
    return keyed_token(key, header, payload)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def sym_ctx(clock: Clock):
    auth = make_auth(clock, jwt=secret_jwt_config(), include_opaque=True)
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        yield auth, ann, clock


@pytest.fixture(params=["secret", "keys"])
async def reader_ctx(request: pytest.FixtureRequest, clock: Clock):
    mode = request.param
    if mode == "secret":
        key: SigningKey | None = None
        cfg = secret_jwt_config()
    else:
        key = SigningKey.generate(kid="k-own")
        cfg = keys_jwt_config(key)
    auth = make_auth(clock, jwt=cfg)
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        yield mode, auth, ann, key, clock


async def test_jwt_issuance_claims_scopes_refresh_and_opaque_coexistence(
    sym_ctx: Any,
) -> None:
    auth, ann, clock = sym_ctx
    limit = TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ})
    issued = await auth.login(ann, policy="mobile", limit=limit)
    assert isinstance(issued, Issued)
    assert issued.token.count(".") == 2
    assert issued.refresh_token is not None
    assert issued.refresh_token.startswith("bnr_")

    header, payload, signature = jwt_parts(issued.token)
    assert header == {"alg": "HS256", "typ": "at+jwt"}
    assert payload["sub"] == str(ann.id)
    assert payload["client_id"] == "mobile"
    assert payload["scope"] == "read-only read"
    assert payload["aud"] == "api"
    assert payload["exp"] - payload["iat"] == 900
    assert signature
    assert [row.kind for row in await JwtToken.find_all().to_list()] == [
        "refresh"
    ]

    found = await auth.identify(bearer(issued.token))
    assert found.principal is not None
    assert found.principal.user.id == ann.id
    assert found.principal.method == "jwt"
    assert found.principal.limit == limit
    assert not auth.can(found.principal, Right.EDIT)

    unscoped = await auth.login(ann, policy="mobile")
    assert "scope" not in jwt_parts(unscoped.token)[1]
    assert (
        await auth.identify(bearer(unscoped.token))
    ).principal.limit is None

    empty_limit = TokenLimit(mode=Mode.READ_ONLY, rights=set())
    empty_scoped = await auth.login(ann, policy="mobile", limit=empty_limit)
    assert (
        await auth.identify(bearer(empty_scoped.token))
    ).principal.limit == empty_limit

    opaque = await auth.login(ann, policy="plain")
    opaque_principal = (await auth.identify(bearer(opaque.token))).principal
    assert opaque_principal is not None
    assert opaque_principal.method == "access"

    assert (
        await auth.identify(bearer(issued.refresh_token))
    ).principal is None

    clock.advance(minutes=5)
    refreshed = await auth.refresh(issued.refresh_token)
    assert isinstance(refreshed, Issued)
    assert refreshed.token != issued.token
    assert (await auth.identify(bearer(refreshed.token))).principal is not None
    assert (await auth.identify(bearer(issued.token))).principal is not None

    clock.advance(minutes=11)
    expired = await auth.identify(bearer(issued.token))
    assert expired.principal is None
    assert expired.reason == IdentifyReason.EXPIRED


async def test_jwt_inactive_or_deleted_user_is_refused(sym_ctx: Any) -> None:
    auth, ann, _clock = sym_ctx
    issued = await auth.login(ann, policy="mobile")
    await ann.set({JwtMember.is_active: False})
    assert (await auth.identify(bearer(issued.token))).principal is None
    await ann.set({JwtMember.is_active: True})
    assert (await auth.identify(bearer(issued.token))).principal is not None
    await ann.delete()
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_jwt_policy_requires_jwt_config_and_signing_key(
    clock: Clock,
) -> None:
    no_jwt = make_auth(clock, jwt=None)
    async with init(*no_jwt.models):
        ann = await no_jwt.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        with pytest.raises(AuthSetupError, match="jwt") as caught:
            await no_jwt.login(ann, policy="mobile")
        assert "access format 'jwt'" in str(caught.value)
        assert "TokenSettings(jwt=JWTConfig(" in str(caught.value)
        assert "Auth(jwt=" not in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "TokenSettings(jwt=JWTConfig(" in caught.value.beanie_hint

    pub = SigningKey.from_pem(
        SigningKey.generate(kid="pub").to_pem(private=False), kid="pub"
    )
    pub_only = make_auth(clock, jwt=keys_jwt_config(pub))
    async with init(*pub_only.models):
        ann = await pub_only.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        with pytest.raises(JWTSetupError, match="signing") as caught_pub:
            await pub_only.login(ann, policy="mobile")
        assert "signing key" in str(caught_pub.value)
        assert caught_pub.value.beanie_hint is not None
        assert "private" in caught_pub.value.beanie_hint.lower()


@pytest.mark.parametrize("alg", ALGORITHMS)
async def test_asymmetric_jwt_round_trip_and_header(
    clock: Clock, alg: str
) -> None:
    key = SigningKey.generate(alg, kid="k-alg")
    auth = make_auth(clock, jwt=keys_jwt_config(key))
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        issued = await auth.login(ann, policy="mobile")
        header, _, _ = jwt_parts(issued.token)
        assert header == {"alg": alg, "typ": "at+jwt", "kid": "k-alg"}
        found = await auth.identify(bearer(issued.token))
        assert found.principal is not None
        assert found.principal.user.id == ann.id


async def test_asymmetric_key_rotation_and_public_key_verification(
    clock: Clock,
) -> None:
    first = SigningKey.generate(kid="k-first")
    auth = make_auth(clock, jwt=keys_jwt_config(first))
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        issued = await auth.login(ann, policy="mobile")
        assert jwt_parts(issued.token)[0]["alg"] == "ES256"

        pub = SigningKey.from_pem(first.to_pem(private=False), kid="k-first")
        verifier = make_auth(clock, jwt=keys_jwt_config(pub))
        assert (
            await verifier.identify(bearer(issued.token))
        ).principal is not None

        second = SigningKey.generate(kid="k-second")
        retired = SigningKey.from_pem(
            first.to_pem(), kid="k-first", sign=False
        )
        rotated = make_auth(clock, jwt=keys_jwt_config(second, retired))
        assert (
            await rotated.identify(bearer(issued.token))
        ).principal is not None
        fresh = await rotated.login(ann, policy="mobile")
        assert jwt_parts(fresh.token)[0]["kid"] == "k-second"
        assert (await auth.identify(bearer(fresh.token))).principal is None

        only_new = make_auth(clock, jwt=keys_jwt_config(second))
        assert (
            await only_new.identify(bearer(issued.token))
        ).principal is None


@pytest.mark.parametrize("alg", ["ES256", "RS256"])
async def test_pyjwt_interoperability_both_directions(alg: str) -> None:
    now = datetime.now(UTC)
    clock = Clock(now)
    key = SigningKey.generate(alg, kid="k-interop")
    auth = make_auth(clock, jwt=keys_jwt_config(key))
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        issued = await auth.login(ann, policy="mobile")
        jwk = KeyRing(key).jwks()["keys"][0]
        public = pyjwt.PyJWK(jwk).key
        header = pyjwt.get_unverified_header(issued.token)
        assert header["kid"] == "k-interop"
        assert header["typ"] == "at+jwt"
        decoded = pyjwt.decode(
            issued.token,
            public,
            algorithms=[header["alg"]],
            audience="api",
            issuer=DEFAULT_ISSUER,
        )
        assert decoded["sub"] == str(ann.id)

        epoch = int(now.timestamp())
        from_pyjwt = pyjwt.encode(
            {
                "iss": DEFAULT_ISSUER,
                "sub": str(ann.id),
                "aud": "api",
                "exp": epoch + 900,
                "iat": epoch,
                "jti": "j-pyjwt",
                "client_id": "mobile",
            },
            key.to_pem().encode(),
            algorithm=alg,
            headers={"kid": "k-interop", "typ": "at+jwt"},
        )
        pub = SigningKey.from_pem(key.to_pem(private=False), kid="k-interop")
        verifier = make_auth(clock, jwt=keys_jwt_config(pub))
        found = await verifier.identify(bearer(from_pyjwt))
        assert found.principal is not None
        assert found.principal.user.id == ann.id


async def test_unified_time_and_leeway_policy(reader_ctx: Any) -> None:
    mode, auth, ann, key, _clock = reader_ctx
    sub = str(ann.id)
    leeway = 30
    just_in = sign_for(mode, key, claims_for(sub, exp=NOW + 1 - leeway))
    assert (await auth.identify(bearer(just_in))).principal is not None

    at_edge = sign_for(mode, key, claims_for(sub, exp=NOW - leeway))
    expired = await auth.identify(bearer(at_edge))
    assert expired.principal is None
    assert expired.reason == IdentifyReason.EXPIRED

    iat_ok = sign_for(mode, key, claims_for(sub, iat=NOW + leeway))
    assert (await auth.identify(bearer(iat_ok))).principal is not None

    iat_future = sign_for(mode, key, claims_for(sub, iat=NOW + leeway + 1))
    assert (await auth.identify(bearer(iat_future))).principal is None

    nbf_future = sign_for(mode, key, claims_for(sub, nbf=NOW + 600))
    assert (await auth.identify(bearer(nbf_future))).principal is None

    huge_exp = sign_for(mode, key, claims_for(sub, exp=HUGE_TIME))
    assert (await auth.identify(bearer(huge_exp))).principal is not None

    for claim_name in ("nbf", "iat"):
        huge_other = sign_for(
            mode, key, claims_for(sub, **{claim_name: HUGE_TIME})
        )
        assert (await auth.identify(bearer(huge_other))).principal is None

    for bad_time in (float("nan"), float("inf"), float("-inf"), True, "soon"):
        bad_exp = sign_for(mode, key, claims_for(sub, exp=bad_time))
        assert (await auth.identify(bearer(bad_exp))).principal is None


async def test_leeway_config_moves_iat_and_exp_limits(clock: Clock) -> None:
    wide = make_auth(clock, jwt=secret_jwt_config(leeway=timedelta(minutes=5)))
    strict = make_auth(clock, jwt=secret_jwt_config(leeway=timedelta(0)))
    async with init(*wide.models):
        ann = await wide.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        token = hs256_token(
            GOOD_HS256_HEADER, claims_for(str(ann.id), iat=NOW + 300)
        )
        assert (await wide.identify(bearer(token))).principal is not None
        assert (await strict.identify(bearer(token))).principal is None


async def test_unified_claims_and_header_policy(reader_ctx: Any) -> None:
    mode, auth, ann, key, _clock = reader_ctx
    sub = str(ann.id)

    for typ in ("AT+JWT", "Application/At+Jwt", "application/at+jwt"):
        ok_typ = sign_for(mode, key, claims_for(sub), {"typ": typ})
        assert (await auth.identify(bearer(ok_typ))).principal is not None

    for bad_typ in ("JWT", "jwt", "", "secevent+jwt"):
        refused_typ = sign_for(mode, key, claims_for(sub), {"typ": bad_typ})
        assert (await auth.identify(bearer(refused_typ))).principal is None

    aud_list_ok = sign_for(mode, key, claims_for(sub, aud=["other", "api"]))
    assert (await auth.identify(bearer(aud_list_ok))).principal is not None

    aud_list_bad = sign_for(
        mode, key, claims_for(sub, aud=["other", 5, "api"])
    )
    assert (await auth.identify(bearer(aud_list_bad))).principal is None

    for missing in ("iss", "sub", "aud", "exp", "iat", "jti", "client_id"):
        body = claims_for(sub)
        del body[missing]
        token = sign_for(mode, key, body)
        assert (await auth.identify(bearer(token))).principal is None

    for changes in (
        {"iss": "https://evil.example"},
        {"aud": "other"},
        {"aud": ["other"]},
        {"sub": ""},
        {"jti": 5},
        {"client_id": 5},
    ):
        token = sign_for(mode, key, claims_for(sub, **changes))
        assert (await auth.identify(bearer(token))).principal is None

    base_header = (
        GOOD_HS256_HEADER
        if mode == "secret"
        else {"alg": key.alg, "typ": "at+jwt", "kid": key.kid}
    )

    def sign_raw(header_with_extra: dict[str, Any]) -> str:
        if mode == "secret":
            return hs256_token(header_with_extra, claims_for(sub))
        assert key is not None
        return sign_signing_key_raw(key, header_with_extra, claims_for(sub))

    # Control: raw-signed valid header is accepted
    assert (
        await auth.identify(bearer(sign_raw(base_header)))
    ).principal is not None

    for header_name in ("jwk", "jku", "x5u", "x5c"):
        signed_forbidden = sign_raw({**base_header, header_name: "x"})
        found = await auth.identify(bearer(signed_forbidden))
        assert found.principal is None
        assert found.reason == IdentifyReason.INVALID

    for crit in ([], ["exp"]):
        signed_crit = sign_raw({**base_header, "crit": crit})
        found = await auth.identify(bearer(signed_crit))
        assert found.principal is None
        assert found.reason == IdentifyReason.INVALID


async def test_rfc_8725_attacks_and_hostile_input(clock: Clock) -> None:
    rsa_key = SigningKey.generate("RS256", kid="k-rsa")
    ec_key = SigningKey.generate("ES256", kid="k-ec")
    asym_auth = make_auth(clock, jwt=keys_jwt_config(ec_key, rsa_key))
    sym_auth = make_auth(clock, jwt=secret_jwt_config())
    async with init(*asym_auth.models):
        ann = await asym_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        sub = str(ann.id)

        # Algorithm confusion: HS256 signed with RSA public key PEM
        head = b64({"alg": "HS256", "typ": "at+jwt", "kid": "k-rsa"})
        body = b64(claims_for(sub))
        pub_secret = rsa_key.to_pem(private=False).encode()
        sig = hmac.new(
            pub_secret, f"{head}.{body}".encode(), hashlib.sha256
        ).digest()
        assert (
            await asym_auth.identify(bearer(f"{head}.{body}.{b64(sig)}"))
        ).principal is None

        # alg=none unsigned token
        none_tok = (
            f"{b64({'alg': 'none', 'typ': 'at+jwt', 'kid': 'k-ec'})}.{body}."
        )
        assert (await asym_auth.identify(bearer(none_tok))).principal is None
        assert (await sym_auth.identify(bearer(none_tok))).principal is None

        # Asymmetric token sent to secret config
        issued = await asym_auth.login(ann, policy="mobile")
        assert (
            await sym_auth.identify(bearer(issued.token))
        ).principal is None

        # Header alg mismatches kid's key alg
        mismatch = keyed_token(
            rsa_key,
            {"alg": "RS256", "typ": "at+jwt", "kid": "k-ec"},
            claims_for(sub),
        )
        assert (await asym_auth.identify(bearer(mismatch))).principal is None

        # Missing, empty, or non-text kid (all signed with the real EC key)
        no_kid = keyed_token(
            ec_key, {"alg": "ES256", "typ": "at+jwt"}, claims_for(sub)
        )
        empty_kid = keyed_token(
            ec_key,
            {"alg": "ES256", "typ": "at+jwt", "kid": ""},
            claims_for(sub),
        )
        list_kid = sign_signing_key_raw(
            ec_key,
            {"alg": "ES256", "typ": "at+jwt", "kid": ["k-ec"]},
            claims_for(sub),
        )
        for bad_kid in (no_kid, empty_kid, list_kid):
            found_kid = await asym_auth.identify(bearer(bad_kid))
            assert found_kid.principal is None
            assert found_kid.reason == IdentifyReason.INVALID

        # Foreign EC curve (P-384) smuggled under P-256 kid
        p384 = ECKey.generate_key("P-384", {"kid": "k-ec"})
        smuggled = jws.serialize_compact(
            {"alg": "ES384", "typ": "at+jwt", "kid": "k-ec"},
            json.dumps(claims_for(sub)).encode(),
            p384,
            algorithms=["ES384"],
        )
        assert (await asym_auth.identify(bearer(smuggled))).principal is None

        # Tampered payload, truncated signature, non-UTF8, deep JSON, garbage
        h_part, p_part, s_part = issued.token.split(".")
        tampered = f"{h_part}.{b64(claims_for('admin'))}.{s_part}"
        non_utf8 = f"{h_part}.{p_part}.\ud800"
        deep_json = f"{b64(b'[' * 2000 + b']' * 2000)}.{p_part}.{s_part}"
        for bad in (
            tampered,
            issued.token[:-6],
            f"{h_part}.{p_part}.",
            non_utf8,
            deep_json,
            "",
            "a.b",
            "a.b.c.d",
            "...",
            "x" * 5000,
        ):
            assert (await asym_auth.identify(bearer(bad))).principal is None
            assert (await sym_auth.identify(bearer(bad))).principal is None

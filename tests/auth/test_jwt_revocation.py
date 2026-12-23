"""Optional JWT deny list, JWT logout, and invalid subject refusal."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BearerTransport,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RevokedJWT,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.keys import KeyRing, SigningKey
from beanie.exceptions import AuthSetupError, TokenReusedError
from tests.support.auth_providers import (
    DEFAULT_ISSUER,
    DEFAULT_SECRET,
    DEFAULT_START,
    hs256_token,
    keyed_token,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"


class RevocationMember(User):
    pass


class RevocationIdentifier(Identifier):
    pass


class RevocationToken(Token):
    pass


class MemberRevokedJWT(RevokedJWT):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = DEFAULT_START

    def __call__(self) -> datetime:
        return self.now


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


def make_auth(
    clock: Clock,
    *,
    symmetric: bool = False,
    revoked_model: type[RevokedJWT] | None = MemberRevokedJWT,
    key: SigningKey | None = None,
) -> tuple[Auth[RevocationMember], SigningKey | None]:
    if symmetric:
        active_key: SigningKey | None = None
        config = JWTConfig(
            secret=DEFAULT_SECRET, issuer=DEFAULT_ISSUER, audience="api"
        )
    else:
        active_key = key or SigningKey.generate(kid="k-rev")
        config = JWTConfig(
            keys=KeyRing(active_key),
            issuer=DEFAULT_ISSUER,
            audience="api",
        )
    auth = Auth(
        user_model=RevocationMember,
        identifier_model=RevocationIdentifier,
        token_model=RevocationToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        tokens=TokenSettings(
            jwt=config,
            jwt_revoked_model=revoked_model,
            policies={"mobile": AccessRefresh(access_format="jwt")},
            backends=[Backend(BearerTransport(), JWTStrategy())],
        ),
        mfa=MFARealm.disabled(),
    )
    return auth, active_key


def sign_custom_jwt(
    *, symmetric: bool, key: SigningKey | None, **changes: Any
) -> str:
    now = int(DEFAULT_START.timestamp())
    payload: dict[str, Any] = {
        "iss": DEFAULT_ISSUER,
        "sub": "6b0757ae44e35b1e3aa63f4a",
        "aud": "api",
        "iat": now,
        "exp": now + 600,
        "jti": "j-rev",
        "client_id": "mobile",
        **changes,
    }
    body = {k: v for k, v in payload.items() if v is not None}
    if symmetric:
        return hs256_token({"alg": "HS256", "typ": "at+jwt"}, body)
    assert key is not None
    return keyed_token(
        key, {"alg": key.alg, "typ": "at+jwt", "kid": key.kid}, body
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(params=["asymmetric", "symmetric"])
async def auth_ctx(request: pytest.FixtureRequest, clock: Clock):
    symmetric = request.param == "symmetric"
    auth, key = make_auth(clock, symmetric=symmetric)
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        yield auth, ann, symmetric, key


async def test_revoked_jwt_stops_working_while_other_tokens_stay_valid(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    first = await auth.login(ann, policy="mobile")
    second = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert isinstance(second, Issued)
    assert (await auth.identify(bearer(first.token))).principal is not None
    assert await auth.revoke_jwt(first.token) is True
    assert (await auth.identify(bearer(first.token))).principal is None
    assert (await auth.identify(bearer(second.token))).principal is not None


async def test_revoking_twice_is_idempotent_and_row_expires_with_token(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert await auth.revoke_jwt(issued.token) is True
    assert await auth.revoke_jwt(issued.token) is True
    assert await MemberRevokedJWT.count() == 1

    row = await MemberRevokedJWT.find_one()
    assert row is not None
    expected = DEFAULT_START + timedelta(minutes=15)
    stored = (
        row.expires_at.replace(tzinfo=UTC)
        if row.expires_at.tzinfo is None
        else row.expires_at
    )
    assert expected <= stored <= expected + timedelta(minutes=2)

    clone = MemberRevokedJWT(jti=row.jti, expires_at=row.expires_at)
    with pytest.raises(DuplicateKeyError):
        await clone.insert()


async def test_revoked_jwt_indexes_are_unique_jti_and_ttl(
    auth_ctx: Any,
) -> None:
    info = await MemberRevokedJWT.get_pymongo_collection().index_information()
    assert info["jti_unique"]["unique"] is True
    assert info["expire"]["expireAfterSeconds"] == 0


async def test_bad_or_expired_jwt_revokes_nothing(
    auth_ctx: Any, clock: Clock
) -> None:
    auth, ann, _sym, _key = auth_ctx
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    head, body, signature = issued.token.split(".")
    tail = "BBBB" if signature.endswith("AAAA") else "AAAA"
    assert (
        await auth.revoke_jwt(f"{head}.{body}.{signature[:-4]}{tail}") is False
    )
    assert await auth.revoke_jwt("not a token") is False
    assert await MemberRevokedJWT.count() == 0

    clock.now += timedelta(hours=1)
    assert await auth.revoke_jwt(issued.token) is False
    assert await MemberRevokedJWT.count() == 0


async def test_deny_list_is_off_without_revoked_model(clock: Clock) -> None:
    auth, _ = make_auth(clock, revoked_model=None)
    assert MemberRevokedJWT not in auth.models
    assert MemberRevokedJWT in make_auth(clock)[0].models
    assert RevokedJWT.Settings.name == "auth_revoked_jwts"
    with pytest.raises(AuthSetupError, match="jwt_revoked_model") as caught:
        await auth.revoke_jwt("a.b.c")
    assert "deny list is off" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "jwt_revoked_model" in caught.value.beanie_hint


async def test_logout_with_jwt_ends_refresh_and_adds_to_deny_list(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    assert await auth.logout(issued.token) is True
    assert await auth.logout(issued.token) is False
    assert await auth.refresh(issued.refresh_token) is None
    assert (await auth.identify(bearer(issued.token))).principal is None
    assert await MemberRevokedJWT.count() == 1


async def test_logout_with_jwt_after_refresh_ended_still_denies_jwt(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    assert await auth.logout(issued.refresh_token) is True
    # logout by refresh token already denied the family's JWTs
    assert await auth.logout(issued.token) is False
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_logout_with_bad_jwt_returns_false_and_keeps_refresh(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    head, body, signature = issued.token.split(".")
    tail = "BBBB" if signature.endswith("AAAA") else "AAAA"
    assert await auth.logout(f"{head}.{body}.{signature[:-4]}{tail}") is False
    assert await auth.logout("a.b.c") is False
    assert await auth.lookup(issued.refresh_token) is not None


async def test_logout_with_jwt_without_deny_list_keeps_jwt_until_exp(
    clock: Clock,
) -> None:
    auth, key = make_auth(clock, revoked_model=None)
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        first = await auth.login(ann, policy="mobile")
        assert isinstance(first, Issued)
        assert first.refresh_token is not None
        assert await auth.logout(first.token) is True
        assert await auth.logout(first.token) is False
        assert await auth.refresh(first.refresh_token) is None
        assert (await auth.identify(bearer(first.token))).principal is not None

        second = await auth.login(ann, policy="mobile")
        assert isinstance(second, Issued)
        assert second.refresh_token is not None
        assert await auth.logout(second.refresh_token) is True
        assert await auth.logout(second.token) is False

        no_sid = sign_custom_jwt(symmetric=False, key=key, sub=str(ann.id))
        assert await auth.logout(no_sid) is False

        clock.now += timedelta(minutes=16)
        assert (await auth.identify(bearer(first.token))).principal is None


@pytest.mark.parametrize(
    "sub", ["not-an-object-id", "", "é" * 5, 12, [1], None]
)
async def test_signed_jwt_with_invalid_or_missing_sub_is_refused(
    auth_ctx: Any, sub: Any
) -> None:
    auth, _ann, symmetric, key = auth_ctx
    token = sign_custom_jwt(symmetric=symmetric, key=key, sub=sub)
    assert await auth.principal_for_jwt(token) is None


async def test_reuse_detection_denies_family_jwts(auth_ctx: Any) -> None:
    auth, ann, _sym, _key = auth_ctx
    first = await auth.login(ann, policy="mobile")
    other = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert isinstance(other, Issued)
    assert first.refresh_token is not None

    rotated = await auth.refresh(first.refresh_token)
    assert isinstance(rotated, Issued)
    assert (await auth.identify(bearer(rotated.token))).principal is not None

    with pytest.raises(TokenReusedError):
        await auth.refresh(first.refresh_token)

    assert (await auth.identify(bearer(rotated.token))).principal is None
    assert (await auth.identify(bearer(first.token))).principal is None
    assert (await auth.identify(bearer(other.token))).principal is not None


async def test_logout_by_refresh_token_denies_family_jwts(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    issued = await auth.login(ann, policy="mobile")
    other = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert isinstance(other, Issued)
    assert issued.refresh_token is not None
    assert (await auth.identify(bearer(issued.token))).principal is not None

    assert await auth.logout(issued.refresh_token) is True
    assert (await auth.identify(bearer(issued.token))).principal is None
    assert (await auth.identify(bearer(other.token))).principal is not None


async def test_logout_by_jwt_denies_other_jwts_of_same_family(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    first = await auth.login(ann, policy="mobile")
    other = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    assert isinstance(other, Issued)
    assert first.refresh_token is not None

    second = await auth.refresh(first.refresh_token)
    assert isinstance(second, Issued)
    assert second.token != first.token

    assert await auth.logout(second.token) is True
    assert (await auth.identify(bearer(second.token))).principal is None
    assert (await auth.identify(bearer(first.token))).principal is None
    assert (await auth.identify(bearer(other.token))).principal is not None


async def test_revoke_all_denies_family_jwts_immediately(
    auth_ctx: Any,
) -> None:
    auth, ann, _sym, _key = auth_ctx
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    rotated = await auth.refresh(issued.refresh_token)
    assert isinstance(rotated, Issued)
    assert (await auth.identify(bearer(rotated.token))).principal is not None

    await auth.revoke_all(ann)
    assert (await auth.identify(bearer(issued.token))).principal is None
    assert (await auth.identify(bearer(rotated.token))).principal is None

    fresh = await auth.login(ann, policy="mobile")
    assert isinstance(fresh, Issued)
    assert fresh.refresh_token is not None
    assert await auth.revoke_all(ann, kinds=("refresh",)) >= 1
    assert await auth.refresh(fresh.refresh_token) is None
    assert (await auth.identify(bearer(fresh.token))).principal is not None


async def test_logout_by_jwt_without_sid_denies_token_idempotently(
    auth_ctx: Any,
) -> None:
    auth, ann, symmetric, key = auth_ctx
    token = sign_custom_jwt(symmetric=symmetric, key=key, sub=str(ann.id))
    assert await auth.principal_for_jwt(token) is not None
    assert await auth.logout(token) is True
    assert await auth.principal_for_jwt(token) is None
    assert await auth.logout(token) is False


async def test_logout_by_jwt_with_unknown_policy_uses_fallback_family_deny_end(
    auth_ctx: Any,
) -> None:
    auth, ann, symmetric, key = auth_ctx
    token = sign_custom_jwt(
        symmetric=symmetric,
        key=key,
        sub=str(ann.id),
        sid="fam-unknown-policy",
        client_id="not-a-configured-policy",
    )
    assert await auth.logout(token) is True
    assert await auth.principal_for_jwt(token) is None
    assert await auth.logout(token) is False

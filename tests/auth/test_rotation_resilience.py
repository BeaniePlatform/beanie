"""Key and secret rotation resilience: same-kid JWKS replacement and MFA unreadable factor."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from joserfc.jwk import RSAKey

from beanie.auth import (
    MFA,
    Auth,
    Backend,
    BearerTransport,
    Factor,
    Identifier,
    Identifiers,
    IdentifyReason,
    MFARealm,
    MongoThrottle,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.external import ExternalJWTStrategy
from tests.support.auth_providers import (
    EXTERNAL_PROVIDER,
    LocalIdP,
    ProviderClock,
    serve_idp,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

TOTP_START = datetime(2090, 1, 1, 12, 0, 7, tzinfo=UTC)
OLD_SECRET = "o" * 40
NEW_SECRET = "n" * 40
PASSWORD = "a long enough password"
ADDRESS = "203.0.113.9"


class RotationMember(User):
    pass


class RotationIdentifier(Identifier):
    pass


class RotationToken(Token):
    pass


class RotationSocial(SocialAccount):
    pass


class TotpClock:
    def __init__(self) -> None:
        self.now = TOTP_START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def totp_code(secret: str, clock: TotpClock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


def make_external_auth(strategy: ExternalJWTStrategy) -> Auth[RotationMember]:
    return Auth(
        user_model=RotationMember,
        identifier_model=RotationIdentifier,
        token_model=RotationToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        social=SocialSettings(social_model=RotationSocial),
        tokens=TokenSettings(backends=[Backend(BearerTransport(), strategy)]),
        mfa=MFARealm.disabled(),
    )


def make_mfa_auth(
    clock: TotpClock,
    *,
    secrets: Secrets,
    throttle: MongoThrottle | None = None,
) -> Auth[RotationMember]:
    return Auth(
        user_model=RotationMember,
        identifier_model=RotationIdentifier,
        token_model=RotationToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=secrets,
        throttle=throttle,
        tokens=TokenSettings(policies={"web": Session()}),
        mfa=MFARealm.required(),
    )


async def test_jwks_refreshes_once_on_signature_mismatch_after_pause_when_kid_reused(
    tmp_path: Path,
) -> None:
    """When an issuer replaces a key under the same kid, a verifier refreshes after pause."""
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_external_auth(strategy)
        async with init(*auth.models):
            user = await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            await auth.link_account(
                user,
                ProviderIdentity(
                    provider=EXTERNAL_PROVIDER, subject="idp-user-1"
                ),
            )

            old_token = idp.token("k1")
            initial = await auth.identify(bearer(old_token))
            assert initial.principal is not None
            assert idp.calls == 1

            # Emergency key replacement reusing the same kid
            idp.keys["k1"] = RSAKey.generate_key(2048, {"kid": "k1"})
            new_token = idp.token("k1")

            # Inside refresh_pause (+10s), mismatch must not trigger a JWKS fetch
            clock.advance(10)
            within_pause = await auth.identify(bearer(new_token))
            assert within_pause.principal is None
            assert within_pause.reason == IdentifyReason.INVALID
            assert idp.calls == 1

            # Past refresh_pause, concurrent requests coalesce to a single JWKS refresh
            clock.advance(110)
            after_replace = await asyncio.gather(
                *(auth.identify(bearer(new_token)) for _ in range(6))
            )
            assert all(r.principal is not None for r in after_replace)
            assert idp.calls == 2

            # Leaked old key is now rejected as INVALID, and repeated failures stay rate-limited
            for _ in range(10):
                leaked = await auth.identify(bearer(old_token))
                assert leaked.principal is None
                assert leaked.reason == IdentifyReason.INVALID
            assert idp.calls == 2


async def test_mfa_unreadable_sealed_factor_does_not_count_as_wrong_code() -> (
    None
):
    """A pod that cannot unseal a factor rotated by a newer pod neither records a failure nor locks out."""
    clock = TotpClock()

    async with init(
        RotationMember,
        RotationIdentifier,
        RotationToken,
        Factor,
        RecoveryCode,
    ) as env:
        throttle = MongoThrottle(
            env.database,
            collection="auth_rotation_throttle",
            clock=clock,
            per_user=5,
            per_address=100,
        )
        old_auth = make_mfa_auth(
            clock, secrets=Secrets(current=OLD_SECRET), throttle=throttle
        )
        new_auth = make_mfa_auth(
            clock,
            secrets=Secrets(current=NEW_SECRET, previous=(OLD_SECRET,)),
            throttle=throttle,
        )
        old_mfa: MFA[RotationMember] = MFA(old_auth, issuer="Acme")
        new_mfa: MFA[RotationMember] = MFA(new_auth, issuer="Acme")

        user = await old_auth.register(
            identifiers={"email": "rot@example.com"}, password=PASSWORD
        )
        enrollment = await old_mfa.begin_totp(user, password=PASSWORD)
        await old_mfa.confirm_totp(user, totp_code(enrollment.secret, clock))

        # Updated pod verifies a right code and reseals the factor with NEW_SECRET
        clock.advance(30)
        assert (
            await new_mfa.verify(
                user, totp_code(enrollment.secret, clock), address=ADDRESS
            )
            is True
        )

        # Repeated calls on OLD_SECRET (>HOUR_LIMIT=10 and >per_user=5) return False
        # without recording failures or locking out either pod
        clock.advance(30)
        for _ in range(12):
            assert (
                await old_mfa.verify(
                    user, totp_code(enrollment.secret, clock), address=ADDRESS
                )
                is False
            )
        row: dict[str, Any] | None = await env.database[
            "auth_factors"
        ].find_one({"user_id": user.id})
        assert row is not None
        assert row["failures"] == []

        # Updated pod still accepts a valid code (not throttled/locked out)
        assert (
            await new_mfa.verify(
                user, totp_code(enrollment.secret, clock), address=ADDRESS
            )
            is True
        )

        # A genuinely wrong code on the updated pod still records a failure
        clock.advance(30)
        wrong = f"{(int(totp_code(enrollment.secret, clock)) + 1) % 10**6:06d}"
        assert await new_mfa.verify(user, wrong, address=ADDRESS) is False
        after_wrong: dict[str, Any] | None = await env.database[
            "auth_factors"
        ].find_one({"user_id": user.id})
        assert after_wrong is not None
        assert len(after_wrong["failures"]) == 1

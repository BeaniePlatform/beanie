"""Overlapping recovery code regeneration guard, conflict error, and lease expiration."""

import asyncio
import base64
import hashlib
import hmac
import struct
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from beanie.auth import (
    MFA,
    Auth,
    Factor,
    Identifier,
    Identifiers,
    MFARealm,
    RecoveryCode,
    Secrets,
    Session,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import (
    AuthError,
    AuthSetupError,
    RecoveryCodesConflictError,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

TOTP_START = datetime(2090, 1, 1, 12, 0, 7, tzinfo=UTC)
SECRET = "k" * 40
PASSWORD = "a long enough password"


class Member(User):
    class Settings:
        name = "mfa_regen_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "mfa_regen_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "mfa_regen_tokens"
        indexes = Token.Settings.indexes


class BrokenRecoveryCode(RecoveryCode):
    class Settings:
        name = "auth_recovery_codes_broken"

    @classmethod
    async def insert_many(
        cls, documents: Any, *args: Any, **kwargs: Any
    ) -> Any:
        await asyncio.sleep(0)
        raise RuntimeError("the write failed")


class Clock:
    def __init__(self) -> None:
        self.now = TOTP_START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def code_now(secret: str, clock: Clock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def make_auth(clock: Clock) -> Auth[Member]:
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        clock=clock,
        tokens=TokenSettings(policies={"web": Session()}),
        secrets=Secrets(current=SECRET),
        mfa=MFARealm.required(),
    )


async def enrolled_user(
    mfa: MFA[Member],
    auth: Auth[Member],
    clock: Clock,
    email: str = "ann@example.com",
) -> Member:
    user = await auth.register(identifiers={"email": email}, password=PASSWORD)
    enrollment = await mfa.begin_totp(user, password=PASSWORD)
    await mfa.confirm_totp(user, code_now(enrollment.secret, clock))
    clock.advance(60)
    return user


async def active_batches(user: Member) -> set[str]:
    rows = await RecoveryCode.find(
        RecoveryCode.user_id == user.id, RecoveryCode.used_at == None
    ).to_list()
    return {row.batch for row in rows}


def test_lease_must_be_positive_duration() -> None:
    auth = make_auth(Clock())
    with pytest.raises(AuthSetupError) as caught:
        MFA(auth, issuer="Acme", recovery_lease=timedelta(0))
    assert caught.value.beanie_hint


async def test_overlapping_regenerations_leave_exactly_one_active_set() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await enrolled_user(mfa, auth, clock)
        for _ in range(5):
            results = await asyncio.gather(
                mfa._make_recovery_codes(ann),
                mfa._make_recovery_codes(ann),
                return_exceptions=True,
            )
            assert any(isinstance(r, list) for r in results)
            assert len(await active_batches(ann)) == 1


async def test_second_overlapping_request_refused_and_guard_is_per_person() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await enrolled_user(mfa, auth, clock, "ann@example.com")
        bob = await enrolled_user(mfa, auth, clock, "bob@example.com")

        token = await mfa._begin_regeneration(ann)
        kept = await active_batches(ann)
        assert len(kept) == 1

        with pytest.raises(RecoveryCodesConflictError) as caught:
            await mfa._make_recovery_codes(ann)
        assert caught.value.beanie_code == "recovery_codes_conflict"
        assert isinstance(caught.value, AuthError)
        assert caught.value.beanie_hint
        assert await active_batches(ann) == kept

        # bob is not blocked by ann's guard
        assert len(await mfa._make_recovery_codes(bob)) == 10

        await mfa._end_regeneration(ann, token)
        assert len(await mfa._make_recovery_codes(ann)) == 10
        after_first = await active_batches(ann)
        assert len(after_first) == 1
        assert after_first != kept


async def test_failed_regeneration_frees_guard_immediately() -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        BrokenRecoveryCode,
    ):
        clock = Clock()
        auth = make_auth(clock)
        ann = await enrolled_user(MFA(auth, issuer="Acme"), auth, clock)
        broken: MFA[Member] = MFA(
            auth, issuer="Acme", recovery_model=BrokenRecoveryCode
        )
        with pytest.raises(RuntimeError, match="the write failed"):
            await broken._make_recovery_codes(ann)
        token = await broken._begin_regeneration(ann)
        assert token


async def test_lease_expiration_exact_boundary_and_late_release() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)

        # default 60s lease
        mfa_default: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await enrolled_user(mfa_default, auth, clock, "ann@example.com")
        first_token = await mfa_default._begin_regeneration(ann)
        clock.advance(59)
        with pytest.raises(RecoveryCodesConflictError):
            await mfa_default._make_recovery_codes(ann)
        clock.advance(2)
        second_token = await mfa_default._begin_regeneration(ann)
        # late release of expired holder does not drop the new holder
        await mfa_default._end_regeneration(ann, first_token)
        with pytest.raises(RecoveryCodesConflictError):
            await mfa_default._make_recovery_codes(ann)
        await mfa_default._end_regeneration(ann, second_token)
        assert len(await mfa_default._make_recovery_codes(ann)) == 10

        # custom 30s lease exact millisecond boundary
        mfa_short: MFA[Member] = MFA(
            auth, issuer="Acme", recovery_lease=timedelta(seconds=30)
        )
        await mfa_short._begin_regeneration(ann)
        clock.advance(29.999)
        with pytest.raises(RecoveryCodesConflictError):
            await mfa_short._make_recovery_codes(ann)
        clock.advance(0.001)
        assert len(await mfa_short._make_recovery_codes(ann)) == 10
        assert len(await active_batches(ann)) == 1

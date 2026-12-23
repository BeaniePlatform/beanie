"""`MFA.is_enrolled()` looks up the user's confirmed TOTP factor in MongoDB
via `MFA._factor()` using a dict filter (BEANI-2362, 1072 A)."""

import pytest

import beanie.auth
from beanie.auth import (
    MFA,
    Auth,
    Enrollment,
    Factor,
    MFARealm,
    RecoveryCode,
    Secrets,
    User,
)
from tests.support.database import init

pytestmark = pytest.mark.feature


class Member(User):
    class Settings:
        name = "mfa_members"


def test_mfa_types_are_exported_from_beanie_auth() -> None:
    for name in ("MFA", "Enrollment", "Factor", "RecoveryCode"):
        assert name in beanie.auth.__all__
    assert beanie.auth.MFA is MFA
    assert beanie.auth.Enrollment is Enrollment
    assert beanie.auth.Factor is Factor
    assert beanie.auth.RecoveryCode is RecoveryCode


async def test_mfa_is_enrolled_queries_factor_collection() -> None:
    async with init(Member, Factor, RecoveryCode):
        auth = Auth(
            user_model=Member,
            secrets=Secrets(current="k" * 32),
            mfa=MFARealm.required(),
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        member = await Member().insert()

        assert await mfa.is_enrolled(member) is False

"""MFA realm configuration across web and worker processes."""

import base64
import hashlib
import hmac
import struct
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from beanie import Document
from beanie.auth import (
    MFA,
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Factor,
    Identifier,
    Identifiers,
    MFARealm,
    RecoveryCode,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import (
    AuthSetupError,
    MFANotConfiguredError,
    SecondFactorRequiredError,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

TOTP_START = datetime(2090, 1, 1, 12, 0, 7, tzinfo=UTC)
SECRET = "k" * 40
PASSWORD = "a long enough password"


class Member(User):
    class Settings:
        name = "mfa_realm_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "mfa_realm_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "mfa_realm_tokens"
        indexes = Token.Settings.indexes


class MemberSocial(SocialAccount):
    class Settings:
        name = "mfa_realm_social"
        indexes = SocialAccount.Settings.indexes


class NeverBoundFactor(Factor):
    class Settings:
        name = "mfa_realm_never_bound_factors"
        indexes = Factor.Settings.indexes


class NotAFactor(Document):
    class Settings:
        name = "mfa_realm_not_a_factor"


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


def make_auth(
    clock: Clock,
    realm: Any,
    *,
    user_model: type[User] = Member,
) -> Auth[Any]:
    return Auth(
        user_model=user_model,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        clock=clock,
        mfa=realm,
        social=SocialSettings(social_model=MemberSocial),
        tokens=TokenSettings(
            policies={"web": Session()},
            backends=[Backend(BasicTransport(), BasicStrategy())],
        ),
        secrets=Secrets(current=SECRET),
    )


async def enroll(mfa: MFA[Any], user: Member, clock: Clock) -> None:
    enrollment = await mfa.begin_totp(user, password=PASSWORD)
    await mfa.confirm_totp(user, code_now(enrollment.secret, clock))


# -- MFARealm object and setup checks ----------------------------------------


def test_realm_object_and_verifier_setup_rules() -> None:
    clock = Clock()
    assert MFARealm.disabled().is_disabled is True
    required = MFARealm.required()
    assert required.is_disabled is False
    assert required.factor_model is Factor

    wrong: Any = "required"
    with pytest.raises(AuthSetupError) as caught:
        make_auth(clock, wrong)
    assert "MFARealm" in caught.value.beanie_hint

    assert make_auth(clock, required).mfa_realm is required

    disabled_auth = make_auth(clock, MFARealm.disabled())
    with pytest.raises(AuthSetupError) as caught:
        MFA(disabled_auth, issuer="Acme")
    assert "disabled" in caught.value.beanie_hint.lower()

    other_realm = MFARealm.required(factor_model=NeverBoundFactor)
    other_auth = make_auth(clock, other_realm)
    assert MFA(other_auth, issuer="Acme").factor_model is NeverBoundFactor

    bad_store_auth = make_auth(
        clock, MFARealm.required(factor_model=NotAFactor)
    )
    with pytest.raises(AuthSetupError) as caught:
        MFA(bad_store_auth, issuer="Acme")
    assert "Factor" in caught.value.beanie_hint

    mismatch_auth = make_auth(clock, MFARealm.required())
    with pytest.raises(AuthSetupError) as caught:
        MFA(mismatch_auth, issuer="Acme", factor_model=NeverBoundFactor)
    assert "realm" in caught.value.beanie_hint.lower()

    with pytest.raises(AuthSetupError) as caught:
        make_auth(clock, None)
    assert "MFARealm" in caught.value.beanie_hint


# -- shared realm across web app and worker ----------------------------------


async def test_worker_without_verifier_refuses_enrolled_and_allows_unenrolled() -> (
    None
):
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        realm = MFARealm.required()
        web = make_auth(clock, realm)
        mfa: MFA[Member] = MFA(web, issuer="Acme")
        worker = make_auth(clock, realm)

        ann = await web.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await worker.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )

        assert await worker.mfa_realm.enrolled(ann) is False
        await enroll(mfa, ann, clock)
        clock.advance(60)
        assert await worker.mfa_realm.enrolled(ann) is True

        with pytest.raises(MFANotConfiguredError) as caught:
            await worker.login(ann, policy="web")
        assert "MFA" in caught.value.beanie_hint

        with pytest.raises(SecondFactorRequiredError):
            await web.login(ann, policy="web")

        assert (await worker.login(bob, policy="web")).token


async def test_disabled_realm_logs_in_and_unbound_store_fails_at_login() -> (
    None
):
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        disabled = make_auth(clock, MFARealm.disabled())
        ann = await disabled.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        assert (await disabled.login(ann, policy="web")).token

        # construction does not read the store; login fails with setup error
        broken = make_auth(
            clock, MFARealm.required(factor_model=NeverBoundFactor)
        )
        with pytest.raises(AuthSetupError) as caught:
            await broken.login(ann, policy="web")
        assert "init_beanie" in caught.value.beanie_hint
        assert caught.value.beanie_code != "mfa_not_configured"

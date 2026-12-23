"""End-to-end public-API scenarios covering the Beanie Auth reference guide."""

import base64
import hashlib
import hmac
import importlib.util
import struct
from datetime import UTC, datetime, timedelta

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    AccessRefresh,
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    LinkPolicy,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RightsSettings,
    Role,
    Secrets,
    Session,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.auth._mfa import MFA, Factor, RecoveryCode
from beanie.exceptions import (
    IdentifierError,
    IdentifierTakenError,
    SecondFactorRequiredError,
    TokenReusedError,
    WeakPasswordError,
)
from tests.support.database import init

pytestmark = pytest.mark.scenario

PASSWORD = "a long password"
START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)


class Member(User):
    company: str = ""

    class Settings:
        name = "scenario_auth_ref_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "scenario_auth_ref_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "scenario_auth_ref_tokens"
        indexes = Token.Settings.indexes


class Clock:
    def __init__(self, start: datetime = START) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


def make_auth(clock: Clock, *, mfa: MFARealm | None = None) -> Auth[Member]:
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email(), Identifiers.username()],
        clock=clock,
        secrets=Secrets(current="a secret of at least 32 bytes, ok"),
        rights=RightsSettings(
            roles=[
                Role(name="viewer", rights={Right.READ}),
                Role(
                    name="editor",
                    rights={Right.READ, Right.CREATE, Right.EDIT},
                ),
            ]
        ),
        tokens=TokenSettings(
            policies={
                "web": Session(
                    idle=timedelta(hours=2), absolute=timedelta(days=14)
                ),
                "script": Bearer(ttl=None),
                "mobile": AccessRefresh(
                    access_ttl=timedelta(minutes=15),
                    refresh_ttl=timedelta(days=30),
                ),
            }
        ),
        mfa=mfa if mfa is not None else MFARealm.disabled(),
    )


async def test_quick_start_register_authenticate_login_identify_and_roles() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken):
        clock = Clock()
        auth = make_auth(clock)

        user = await auth.register(
            identifiers={"email": "ann@example.com", "username": "ann"},
            password=PASSWORD,
            roles=["editor"],
            company="Acme",
        )
        assert user.company == "Acme"

        found = await auth.authenticate("ann", PASSWORD)
        assert found is not None
        assert found.id == user.id
        assert await auth.authenticate("ann", "wrong password") is None

        issued = await auth.login(user, policy="web")
        principal = (
            await auth.identify(
                RequestInfo(cookies={"beanie_session": issued.token})
            )
        ).principal
        assert principal is not None
        assert auth.can(principal, Right.READ) is True
        assert auth.can(principal, Right.EDIT) is True
        assert auth.can(principal, Right.CREATE) is True
        assert auth.can(principal, Right.DELETE) is False


async def test_register_refusals_and_password_policy() -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        clock = Clock()
        auth = make_auth(clock)
        await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        with pytest.raises(IdentifierError):
            await auth.register(
                identifiers={"email": "nope"}, password=PASSWORD
            )
        with pytest.raises(IdentifierTakenError):
            await auth.register(
                identifiers={"email": "ANN@example.com"}, password=PASSWORD
            )
        with pytest.raises(WeakPasswordError):
            await auth.register(
                identifiers={"email": "bob@example.com"}, password="x"
            )

        strict = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(min_length=12),
            mfa=MFARealm.required(),
        )
        with pytest.raises(WeakPasswordError):
            await strict.register(
                identifiers={"email": "a@example.com"}, password="eleven char"
            )


async def test_refresh_reuse_logout_revoke_bearer_expiry_and_password_change() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken):
        clock = Clock()
        auth = make_auth(clock)
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )

        # refresh token single-use and reuse detection
        first = await auth.login(
            user,
            policy="mobile",
            limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
        )
        assert first.refresh_token is not None
        second = await auth.refresh(first.refresh_token)
        assert second is not None
        assert second.token != first.token
        with pytest.raises(TokenReusedError):
            await auth.refresh(first.refresh_token)
        assert await auth.lookup(second.token) is None

        # logout, revoke_all, tokens listing
        web = await auth.login(user, policy="web")
        script = await auth.login(user, policy="script", name="ci")
        assert len(await auth.tokens(user)) == 2
        assert await auth.logout(web.token) is True
        assert await auth.logout(web.token) is False
        assert await auth.revoke_all(user, kinds=["api"]) == 1
        assert await auth.lookup(script.token) is None

        # bearer token shorter expiry
        short = await auth.login(
            user, policy="script", expires_at=clock.now + timedelta(hours=1)
        )
        assert short.expires_at == clock.now + timedelta(hours=1)
        clock.now += timedelta(hours=2)
        assert await auth.lookup(short.token) is None

        # password change revokes sessions and keeps api tokens
        web2 = await auth.login(user, policy="web")
        script2 = await auth.login(user, policy="script")
        await auth.set_password(user, "a new long password")
        assert await auth.lookup(web2.token) is None
        assert await auth.lookup(script2.token) is not None
        assert await auth.authenticate("ann@example.com", PASSWORD) is None
        assert (
            await auth.authenticate("ann@example.com", "a new long password")
            is not None
        )


async def test_reset_link_works_once() -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        clock = Clock()
        sent: list[str] = []
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            clock=clock,
            secrets=Secrets(current="a secret of at least 32 bytes, ok"),
            links=LinkSettings(
                on_reset_requested=lambda user, link: sent.append(link)
            ),
            mfa=MFARealm.required(),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        assert await auth.request_reset("ann@example.com") is None
        assert await auth.request_reset("nobody@example.com") is None
        assert len(sent) == 1
        again = await auth.reset_password(sent[0], "a new long password")
        assert again is not None
        assert again.id == user.id
        assert (
            await auth.reset_password(sent[0], "another long password") is None
        )


def test_link_policy_defaults_no_django_package_and_django_hash_rehash() -> (
    None
):
    policy = LinkPolicy()
    assert (
        policy.create,
        policy.link_by_email,
    ) == (False, False)
    assert importlib.util.find_spec("beanie.django") is None

    salt = "somesalt"
    rounds = 600000
    raw = hashlib.pbkdf2_hmac(
        "sha256", b"the old password", salt.encode(), rounds
    )
    stored = f"pbkdf2_sha256${rounds}${salt}${base64.b64encode(raw).decode()}"
    hasher = PasswordHasher()
    result = hasher.verify("the old password", stored)
    assert result.ok
    assert result.needs_rehash
    assert not hasher.verify("wrong", stored).ok


async def test_totp_enroll_confirm_verify_and_login_gate_scenario() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock(START.replace(second=7))
        auth = make_auth(clock, mfa=MFARealm.required())
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )

        enrollment = await mfa.begin_totp(user, password=PASSWORD)
        assert enrollment.uri.startswith("otpauth://totp/Acme:")

        def code_now() -> str:
            padded = enrollment.secret + "=" * (-len(enrollment.secret) % 8)
            raw = base64.b32decode(padded, casefold=True)
            step = int(clock.now.timestamp()) // 30
            digest = hmac.new(
                raw, struct.pack(">Q", step), hashlib.sha1
            ).digest()
            offset = digest[-1] & 0x0F
            number = (
                struct.unpack(">I", digest[offset : offset + 4])[0]
                & 0x7FFFFFFF
            )
            return f"{number % 1_000_000:06d}"

        recovery = await mfa.confirm_totp(user, code_now())
        assert len(recovery) == 10
        assert await mfa.is_enrolled(user) is True

        with pytest.raises(SecondFactorRequiredError) as caught:
            await auth.login(user, policy="web")
        assert caught.value.pending

        clock.now += timedelta(seconds=30)
        code = code_now()
        assert await mfa.verify(user, code) is True
        assert await mfa.verify(user, code) is False
        assert await mfa.verify(user, recovery[0]) is True
        assert await mfa.verify(user, recovery[0]) is False

"""TOTP enrollment, verification, recovery codes, secret rotation, hardening, and challenges."""

import asyncio
import base64
import hashlib
import hmac
import struct
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from beanie.auth import (
    MFA,
    Auth,
    AuthResult,
    Factor,
    Identifier,
    Identifiers,
    LoginThrottle,
    MFARealm,
    MongoThrottle,
    RecoveryCode,
    RequestInfo,
    Secrets,
    Session,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import (
    AuthSetupError,
    MFAStateError,
    ReauthenticationRequiredError,
    TooManyAttemptsError,
    WrongCodeError,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

TOTP_START = datetime(2090, 1, 1, 12, 0, 7, tzinfo=UTC)
SECRET = "k" * 40
OLD_SECRET = "o" * 40
PASSWORD = "a long enough password"
ADDRESS = "203.0.113.9"


class Member(User):
    class Settings:
        name = "mfa_totp_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "mfa_totp_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "mfa_totp_tokens"
        indexes = Token.Settings.indexes


class Clock:
    def __init__(self) -> None:
        self.now = TOTP_START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def code_now(secret: str, clock: Clock, shift: int = 0) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30 + shift
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def make_auth(clock: Clock, **extra: Any) -> Auth[Member]:
    options: dict[str, Any] = {
        "secrets": Secrets(current=SECRET),
        "tokens": TokenSettings(policies={"web": Session()}),
    }
    options.update(extra)
    options.setdefault("mfa", MFARealm.required())
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        clock=clock,
        **options,
    )


def make_hardening_auth(clock: Clock, **extra: Any) -> Auth[Member]:
    extra.setdefault(
        "throttle", LoginThrottle(slow_delay=0, per_address=10_000)
    )
    return make_auth(clock, **extra)


async def enroll(
    mfa: MFA[Member], user: Member, clock: Clock
) -> tuple[str, list[str]]:
    enrollment = await mfa.begin_totp(user, password=PASSWORD)
    codes = await mfa.confirm_totp(user, code_now(enrollment.secret, clock))
    return enrollment.secret, codes


# -- setup and previous secrets validation -----------------------------------


def test_mfa_requires_auth_secrets() -> None:
    clock = Clock()
    auth = make_auth(clock, secrets=None)
    with pytest.raises(AuthSetupError, match="secret") as caught:
        MFA(auth, issuer="Acme")
    assert caught.value.beanie_hint


def test_mfa_requires_issuer() -> None:
    clock = Clock()
    auth = make_auth(clock)
    with pytest.raises(AuthSetupError, match="issuer") as caught:
        MFA(auth, issuer="")
    assert "authenticator app" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "previous_secret",
    [
        pytest.param("previous-secret-for-constructor-test", id="text"),
        pytest.param(b"previous-secret-for-constructor-test", id="bytes"),
    ],
)
def test_bare_previous_secret_is_refused_and_not_repeated(
    previous_secret: str | bytes,
) -> None:
    with pytest.raises(ValidationError, match="previous") as caught:
        Secrets.model_validate(
            {
                "current": "current-secret-for-constructor-test",
                "previous": previous_secret,
            }
        )
    assert "previous-secret-for-constructor-test" not in str(caught.value)


@pytest.mark.parametrize(
    "short_secret",
    [
        pytest.param("x" * 31, id="text"),
        pytest.param(b"x" * 31, id="bytes"),
        pytest.param(
            "\N{LATIN SMALL LETTER E WITH ACUTE}" * 15 + "x", id="utf8"
        ),
    ],
)
def test_previous_secret_shorter_than_32_bytes_is_refused_and_not_repeated(
    short_secret: str | bytes,
) -> None:
    previous = "previous-secret-for-constructor-test"
    with pytest.raises(ValidationError, match="32 bytes") as caught:
        Secrets(
            "current-secret-for-constructor-test",
            previous=[previous, short_secret],
        )
    shown = (
        short_secret.decode()
        if isinstance(short_secret, bytes)
        else short_secret
    )
    assert shown not in str(caught.value)
    assert previous not in str(caught.value)


def test_mfa_accepts_previous_secrets_at_byte_limit() -> None:
    auth = Auth(
        user_model=Member,
        secrets=Secrets(
            "current-secret-for-constructor-test",
            previous=[
                "\N{LATIN SMALL LETTER E WITH ACUTE}" * 16,
                b"x" * 32,
            ],
        ),
        mfa=MFARealm.required(),
    )
    mfa: MFA[Member] = MFA(auth, issuer="Acme")
    assert mfa.issuer == "Acme"


# -- enrolling ---------------------------------------------------------------


async def test_begin_returns_secret_and_otpauth_uri() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        enrollment = await mfa.begin_totp(ann, password=PASSWORD)
        assert len(enrollment.secret) == 32
        assert enrollment.uri.startswith("otpauth://totp/Acme%20Corp:")
        assert f"secret={enrollment.secret}" in enrollment.uri
        assert "ann%40example.com" in enrollment.uri
        assert await mfa.is_enrolled(ann) is False


async def test_confirm_totp_enrolls_and_returns_ten_recovery_codes() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        enrollment = await mfa.begin_totp(ann, password=PASSWORD)
        codes = await mfa.confirm_totp(ann, code_now(enrollment.secret, clock))
        assert await mfa.is_enrolled(ann) is True
        assert len(codes) == 10
        assert len(set(codes)) == 10
        assert all(
            [len(g) for g in code.split("-")] == [4, 4, 4, 4] for code in codes
        )


async def test_wrong_code_does_not_confirm_and_confirm_without_begin_refused() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        with pytest.raises(MFAStateError, match="begin"):
            await mfa.confirm_totp(ann, "123456")

        enrollment = await mfa.begin_totp(ann, password=PASSWORD)
        wrong = f"{(int(code_now(enrollment.secret, clock)) + 1) % 10**6:06d}"
        with pytest.raises(WrongCodeError, match="code"):
            await mfa.confirm_totp(ann, wrong, address=ADDRESS)
        assert await mfa.is_enrolled(ann) is False


async def test_rebeginning_replaces_unconfirmed_and_confirmed_cannot_rebegin() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        first = await mfa.begin_totp(ann, password=PASSWORD)
        second = await mfa.begin_totp(ann, password=PASSWORD)
        assert first.secret != second.secret
        with pytest.raises(WrongCodeError):
            await mfa.confirm_totp(ann, code_now(first.secret, clock))
        await mfa.confirm_totp(ann, code_now(second.secret, clock))
        assert await mfa.is_enrolled(ann) is True

        with pytest.raises(MFAStateError, match="already"):
            await mfa.begin_totp(ann, password=PASSWORD)


# -- storage sealing, user binding, and repr ---------------------------------


async def test_secret_and_recovery_codes_are_stored_sealed_and_hidden_in_repr() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ) as env:
        db = env.database
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        secret, codes = await enroll(mfa, ann, clock)
        raw = await db["auth_factors"].find_one({"user_id": ann.id})
        assert raw is not None
        assert secret not in str(raw)
        version, kid, _body = raw["sealed"].split(":", 2)
        assert version == "v1"
        assert len(kid) == 8

        stored_codes = [
            row
            async for row in db["auth_recovery_codes"].find(
                {"user_id": ann.id}
            )
        ]
        assert len(stored_codes) == 10
        plain = hashlib.sha256(
            b"beanie.auth.recovery:" + codes[0].replace("-", "").encode()
        ).hexdigest()
        bare = hashlib.sha256(codes[0].replace("-", "").encode()).hexdigest()
        stored_hashes = {row["code_hash"] for row in stored_codes}
        assert plain not in stored_hashes
        assert bare not in stored_hashes
        for code in codes:
            assert code not in str(stored_codes)
            assert code.replace("-", "") not in str(stored_codes)

        factor = await Factor.find_one(Factor.user_id == ann.id)
        assert secret not in repr(factor)
        assert secret not in str(factor)
        assert codes[0] not in repr(await RecoveryCode.find_one())


async def test_sealed_secret_is_bound_to_user_and_auth_secret() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ) as env:
        db = env.database
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        ann_secret, ann_codes = await enroll(mfa, ann, clock)
        await enroll(mfa, bob, clock)
        mine = await db["auth_factors"].find_one({"user_id": ann.id})
        assert mine is not None
        await db["auth_factors"].update_one(
            {"user_id": bob.id}, {"$set": {"sealed": mine["sealed"]}}
        )
        clock.advance(60)
        assert await mfa.verify(bob, code_now(ann_secret, clock)) is False

        other: MFA[Member] = MFA(
            make_auth(clock, secrets=Secrets(current="z" * 40)), issuer="Acme"
        )
        assert await other.is_enrolled(ann) is True
        assert await other.verify(ann, "123456") is False
        assert await other.verify(ann, ann_codes[0]) is False


# -- verification and single-use guarantees ----------------------------------


async def test_totp_code_works_once_rejects_older_and_wrong_codes() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        assert await mfa.verify(ann, "123456") is False

        secret, _codes = await enroll(mfa, ann, clock)
        clock.advance(30)
        code = code_now(secret, clock)
        assert await mfa.verify(ann, code) is True
        assert await mfa.verify(ann, code) is False

        clock.advance(60)
        older = code_now(secret, clock, shift=-1)
        newer = code_now(secret, clock, shift=1)
        assert await mfa.verify(ann, newer) is True
        assert await mfa.verify(ann, older) is False

        clock.advance(60)
        wrong = f"{(int(code_now(secret, clock)) + 1) % 10**6:06d}"
        assert await mfa.verify(ann, wrong) is False


async def test_concurrent_verify_with_same_totp_or_recovery_code_allows_one() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        secret, codes = await enroll(mfa, ann, clock)
        clock.advance(60)
        code = code_now(secret, clock)
        totp_results = await asyncio.gather(
            *(mfa.verify(ann, code) for _ in range(5))
        )
        assert totp_results.count(True) == 1

        clock.advance(1000)
        rec_results = await asyncio.gather(
            *(mfa.verify(ann, codes[0]) for _ in range(5))
        )
        assert rec_results.count(True) == 1


# -- recovery codes and disabling --------------------------------------------


async def test_recovery_codes_work_once_ignore_formatting_and_are_user_scoped() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        secret, ann_codes = await enroll(mfa, ann, clock)
        await enroll(mfa, bob, clock)

        assert await mfa.verify(ann, ann_codes[0]) is True
        assert await mfa.verify(ann, ann_codes[0]) is False
        assert (
            await mfa.verify(ann, ann_codes[1].replace("-", " ").upper())
            is True
        )
        assert await mfa.verify(bob, ann_codes[2]) is False

        with pytest.raises(WrongCodeError, match="code"):
            await mfa.new_recovery_codes(ann, "000000")

        clock.advance(60)
        fresh = await mfa.new_recovery_codes(ann, code_now(secret, clock))
        assert len(fresh) == 10
        assert (
            await RecoveryCode.find(RecoveryCode.user_id == ann.id).count()
            == 10
        )
        assert await mfa.verify(ann, ann_codes[2]) is False
        assert await mfa.verify(ann, fresh[0]) is True


async def test_disable_requires_right_code_clears_codes_and_allows_reenroll() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        secret, _codes = await enroll(mfa, ann, clock)
        with pytest.raises(WrongCodeError, match="code"):
            await mfa.disable(ann, "000000")
        assert await mfa.is_enrolled(ann) is True

        clock.advance(60)
        await mfa.disable(ann, code_now(secret, clock))
        assert await mfa.is_enrolled(ann) is False
        assert (
            await RecoveryCode.find(RecoveryCode.user_id == ann.id).count()
            == 0
        )

        await enroll(mfa, ann, clock)
        assert await mfa.is_enrolled(ann) is True


# -- throttling and hard per-user limits -------------------------------------


async def test_wrong_codes_throttle_clears_on_success_and_is_separate_from_password() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(
            clock, throttle=LoginThrottle(per_user=3, per_address=1000)
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        secret, _codes = await enroll(mfa, ann, clock)
        clock.advance(60)
        for _ in range(2):
            assert await mfa.verify(ann, "000000", address=ADDRESS) is False
        assert (
            await mfa.verify(ann, code_now(secret, clock), address=ADDRESS)
            is True
        )

        clock.advance(30)
        for _ in range(3):
            assert await mfa.verify(ann, "000000", address=ADDRESS) is False
        with pytest.raises(TooManyAttemptsError):
            await mfa.verify(ann, code_now(secret, clock), address=ADDRESS)

        # password login counter is separate from MFA counter
        assert (
            await auth.authenticate(
                "ann@example.com", PASSWORD, address=ADDRESS
            )
            is not None
        )


async def test_hard_limit_locks_user_across_addresses_and_instances() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ) as env:
        db = env.database
        clock = Clock()
        auth = make_hardening_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        secret, _codes = await enroll(mfa, ann, clock)
        clock.advance(60)
        for number in range(10):
            assert (
                await mfa.verify(ann, "000000", address=f"10.0.0.{number}")
                is False
            )
        with pytest.raises(TooManyAttemptsError):
            await mfa.verify(ann, code_now(secret, clock), address="10.9.9.9")

        other: MFA[Member] = MFA(
            make_hardening_auth(clock, throttle=LoginThrottle()), issuer="Acme"
        )
        with pytest.raises(TooManyAttemptsError):
            await other.verify(ann, "000000", address="10.5.5.5")

        # after 15 minutes the lock ends, but one more wrong code relocks
        clock.advance(16 * 60)
        assert await mfa.verify(ann, "000000", address="10.8.8.8") is False
        with pytest.raises(TooManyAttemptsError):
            await mfa.verify(ann, "000000", address="10.8.8.9")

        # 100 failures in a day lock for a day
        clock.advance(16 * 60)
        spread = [
            clock.now - timedelta(hours=2, minutes=13 * n) for n in range(99)
        ]
        await db["auth_factors"].update_one(
            {"user_id": ann.id},
            {"$set": {"failures": spread, "locked_until": None}},
        )
        assert await mfa.verify(ann, "000000", address="10.6.6.6") is False
        with pytest.raises(TooManyAttemptsError) as caught:
            await mfa.verify(ann, code_now(secret, clock), address="10.7.7.7")
        assert caught.value.wait > 20 * 3600


async def test_right_code_does_not_wipe_hard_limit_failures() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_hardening_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        secret, _codes = await enroll(mfa, ann, clock)
        clock.advance(60)
        for number in range(9):
            await mfa.verify(ann, "000000", address=f"10.0.0.{number}")
        assert (
            await mfa.verify(ann, code_now(secret, clock), address="10.1.1.1")
            is True
        )
        assert await mfa.verify(ann, "000000", address="10.1.1.2") is False
        with pytest.raises(TooManyAttemptsError):
            await mfa.verify(ann, "000000", address="10.1.1.3")


# -- secret rotation ---------------------------------------------------------


async def test_secret_rotation_reads_old_and_reseals_with_new_key() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ) as env:
        db = env.database
        clock = Clock()
        old_auth = make_hardening_auth(
            clock, secrets=Secrets(current=OLD_SECRET)
        )
        old_mfa: MFA[Member] = MFA(old_auth, issuer="Acme")
        user = await old_auth.register(
            identifiers={"email": "rot@example.com"}, password=PASSWORD
        )
        secret, codes = await enroll(old_mfa, user, clock)
        before_row = await db["auth_factors"].find_one({"user_id": user.id})
        assert before_row is not None
        before = before_row["sealed"]

        clock.advance(60)
        without_old: MFA[Member] = MFA(
            make_hardening_auth(clock, secrets=Secrets(current=SECRET)),
            issuer="Acme",
        )
        assert await without_old.verify(user, code_now(secret, clock)) is False

        rotated: MFA[Member] = MFA(
            make_hardening_auth(
                clock, secrets=Secrets(current=SECRET, previous=(OLD_SECRET,))
            ),
            issuer="Acme",
        )
        assert await rotated.verify(user, codes[0]) is True
        assert await rotated.verify(user, code_now(secret, clock)) is True

        after_row = await db["auth_factors"].find_one({"user_id": user.id})
        assert after_row is not None
        assert after_row["sealed"].split(":")[1] != before.split(":")[1]

        clock.advance(30)
        assert await without_old.verify(user, code_now(secret, clock)) is True


# -- enrollment step-up password / recent login ------------------------------


async def test_begin_totp_requires_password_or_recent_login_and_throttles() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_hardening_auth(
            clock, throttle=LoginThrottle(per_user=3, per_address=1000)
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "step@example.com"}, password=PASSWORD
        )
        with pytest.raises(ReauthenticationRequiredError, match="password"):
            await mfa.begin_totp(ann)
        for _ in range(2):
            with pytest.raises(
                ReauthenticationRequiredError, match="password"
            ):
                await mfa.begin_totp(ann, password="a wrong password entirely")
        with pytest.raises(TooManyAttemptsError):
            await mfa.begin_totp(ann, password=PASSWORD)

        sso = await auth.register(identifiers={"email": "sso@example.com"})
        with pytest.raises(ReauthenticationRequiredError, match="session"):
            await mfa.begin_totp(sso)
        await auth.login(sso, policy="web")
        sso_row = await MemberToken.find_one({"user_id": sso.id})
        assert sso_row is not None
        sso_principal = AuthResult(user=sso, token=sso_row, method="session")
        assert (await mfa.begin_totp(sso, principal=sso_principal)).secret
        clock.advance(11 * 60)
        fresh = await Member.get(sso.id)
        assert fresh is not None
        with pytest.raises(ReauthenticationRequiredError, match="session"):
            await mfa.begin_totp(fresh, principal=sso_principal)


async def test_enrollment_password_clears_only_its_own_failures() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ) as env:
        db = env.database
        clock = Clock()
        mem_throttle = LoginThrottle(per_user=2)
        auth = make_hardening_auth(clock, throttle=mem_throttle)
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        user = await auth.register(
            identifiers={"email": "mem@example.com"}, password=PASSWORD
        )
        code_key = f"mfa:{user.id}"
        mem_throttle.failed(code_key, None)
        mem_throttle.failed(code_key, None)
        code_entries = mem_throttle.tracked

        with pytest.raises(ReauthenticationRequiredError, match="password"):
            await mfa.begin_totp(user, password="a wrong password entirely")
        assert mem_throttle.tracked > code_entries

        assert (await mfa.begin_totp(user, password=PASSWORD)).secret
        assert mem_throttle.tracked == code_entries
        assert mem_throttle.wait(code_key, None) > 0

        counters = db["auth_enrollment_password_throttle"]
        mongo_throttle = MongoThrottle(
            db, collection=counters.name, clock=clock
        )
        mongo_auth = make_hardening_auth(clock, throttle=mongo_throttle)
        mongo_mfa: MFA[Member] = MFA(mongo_auth, issuer="Acme")
        user2 = await mongo_auth.register(
            identifiers={"email": "mongo@example.com"}, password=PASSWORD
        )
        await mongo_throttle.failed(f"mfa:{user2.id}", None)
        code_counters = await counters.find().sort("_id").to_list()
        assert code_counters

        with pytest.raises(ReauthenticationRequiredError, match="password"):
            await mongo_mfa.begin_totp(
                user2, password="a long enough passwrod"
            )
        assert await counters.count_documents({"failures": 1}) > len(
            code_counters
        )

        assert (await mongo_mfa.begin_totp(user2, password=PASSWORD)).secret
        assert await counters.find().sort("_id").to_list() == code_counters


# -- concurrent races and attempt reservation --------------------------------


class BlindToRows(MFA[Member]):
    async def _factor(self, user: Member) -> Factor | None:
        return None


class ConfirmedByARival(MFA[Member]):
    rival: MFA[Member] | None = None
    code: str = ""

    async def _guard(
        self, user: Member, found: Factor, address: str | None
    ) -> None:
        rival, self.rival = self.rival, None
        if rival is not None:
            await rival.confirm_totp(user, self.code)
        await super()._guard(user, found, address)


async def test_concurrent_begin_and_confirm_races() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_hardening_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        results = await asyncio.gather(
            *(mfa.begin_totp(ann, password=PASSWORD) for _ in range(5)),
            return_exceptions=True,
        )
        for result in results:
            assert not isinstance(result, Exception) or isinstance(
                result, MFAStateError
            ), repr(result)
        assert await Factor.find(Factor.user_id == ann.id).count() == 1

        late = BlindToRows(auth, issuer="Acme Corp")
        with pytest.raises(MFAStateError, match="right now") as caught:
            await late.begin_totp(ann, password=PASSWORD)
        assert isinstance(caught.value.__cause__, DuplicateKeyError)

        enrollment = await mfa.begin_totp(ann, password=PASSWORD)
        code = code_now(enrollment.secret, clock)
        confirm_results = await asyncio.gather(
            *(mfa.confirm_totp(ann, code) for _ in range(4)),
            return_exceptions=True,
        )
        winners = [r for r in confirm_results if isinstance(r, list)]
        assert len(winners) == 1
        assert (
            await RecoveryCode.find(RecoveryCode.user_id == ann.id).count()
            == 10
        )
        clock.advance(60)
        assert await mfa.verify(ann, winners[0][0]) is True

        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        bob_enrollment = await mfa.begin_totp(bob, password=PASSWORD)
        rival_mfa = ConfirmedByARival(auth, issuer="Acme Corp")
        rival_mfa.rival = MFA(auth, issuer="Acme Corp")
        rival_mfa.code = code_now(bob_enrollment.secret, clock)
        with pytest.raises(MFAStateError, match="no enrollment"):
            await rival_mfa.confirm_totp(bob, rival_mfa.code)
        assert rival_mfa.rival is None
        assert (
            await RecoveryCode.find(RecoveryCode.user_id == bob.id).count()
            == 10
        )


async def test_parallel_attempt_reservations_enforce_exact_limits() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ) as env:
        db = env.database
        clock = Clock()
        pw_throttle = MongoThrottle(
            db,
            collection="auth_enrollment_reservation",
            per_user=3,
            slow_delay=0,
            per_address=10_000,
        )
        pw_auth = make_hardening_auth(clock, throttle=pw_throttle)
        pw_mfa: MFA[Member] = MFA(pw_auth, issuer="Acme")
        user1 = await pw_auth.register(
            identifiers={"email": "pw@example.com"}, password=PASSWORD
        )
        pw_results = await asyncio.gather(
            *(
                pw_mfa.begin_totp(user1, password="a wrong password!!")
                for _ in range(12)
            ),
            return_exceptions=True,
        )
        assert (
            sum(
                isinstance(r, ReauthenticationRequiredError)
                for r in pw_results
            )
            == 3
        )
        assert (
            sum(isinstance(r, TooManyAttemptsError) for r in pw_results) == 9
        )

        code_throttle = MongoThrottle(
            db,
            collection="auth_code_reservation",
            per_user=3,
            slow_delay=0,
            per_address=10_000,
        )
        code_auth = make_hardening_auth(clock, throttle=code_throttle)
        code_mfa: MFA[Member] = MFA(code_auth, issuer="Acme")
        user2 = await code_auth.register(
            identifiers={"email": "code@example.com"}, password=PASSWORD
        )
        await enroll(code_mfa, user2, clock)
        clock.advance(60)
        code_results = await asyncio.gather(
            *(
                code_mfa.verify(user2, "000000", address="10.0.0.1")
                for _ in range(12)
            ),
            return_exceptions=True,
        )
        assert code_results.count(False) == 3
        assert (
            sum(isinstance(r, TooManyAttemptsError) for r in code_results) == 9
        )

        addr_throttle = MongoThrottle(
            db,
            collection="auth_code_address",
            per_user=10,
            per_address=2,
            slow_delay=0,
        )
        addr_auth = make_hardening_auth(clock, throttle=addr_throttle)
        addr_mfa: MFA[Member] = MFA(addr_auth, issuer="Acme")
        people: list[tuple[Member, str]] = []
        for name in ("one", "two", "three"):
            person = await addr_auth.register(
                identifiers={"email": f"{name}@example.com"}, password=PASSWORD
            )
            people.append((person, (await enroll(addr_mfa, person, clock))[0]))
        clock.advance(60)
        for person, _secret in people[:2]:
            assert (
                await addr_mfa.verify(person, "000000", address="10.0.0.1")
                is False
            )
        third, third_secret = people[2]
        with pytest.raises(TooManyAttemptsError):
            await addr_mfa.verify(
                third, code_now(third_secret, clock), address="10.0.0.1"
            )
        assert (
            await addr_mfa.verify(
                third, code_now(third_secret, clock), address="10.0.0.2"
            )
            is True
        )


async def test_right_enrollment_password_returns_reserved_attempts() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ) as env:
        db = env.database
        clock = Clock()
        throttle = MongoThrottle(
            db,
            collection="auth_enrollment_give_back",
            per_user=2,
            slow_delay=0,
            per_address=10_000,
        )
        auth = make_hardening_auth(clock, throttle=throttle)
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        user = await auth.register(
            identifiers={"email": "back@example.com"}, password=PASSWORD
        )
        with pytest.raises(ReauthenticationRequiredError, match="password"):
            await mfa.begin_totp(user, password="a wrong password!!")
        assert (await mfa.begin_totp(user, password=PASSWORD)).secret
        with pytest.raises(ReauthenticationRequiredError, match="password"):
            await mfa.begin_totp(user, password="a wrong password!!")
        with pytest.raises(ReauthenticationRequiredError, match="password"):
            await mfa.begin_totp(user, password="a wrong password!!")
        with pytest.raises(TooManyAttemptsError):
            await mfa.begin_totp(user, password=PASSWORD)


# -- pending login challenge -------------------------------------------------


async def test_pending_login_challenge_lifecycle() -> None:
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        clock = Clock()
        auth = make_auth(clock)
        mfa: MFA[Member] = MFA(auth, issuer="Acme Corp")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        with pytest.raises(MFAStateError, match="not enrolled"):
            await mfa.challenge(ann, policy="web")

        secret, codes = await enroll(mfa, ann, clock)
        pending = await mfa.challenge(ann, policy="web")

        # pending token is not a session or bearer token
        assert (
            await auth.identify(
                RequestInfo(cookies={"beanie_session": pending})
            )
        ).principal is None
        assert (
            await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {pending}"})
            )
        ).principal is None

        # wrong code, tampered pending, wrong link purpose fail
        assert await mfa.finish(pending, "000000", address=ADDRESS) is None
        broken = pending[:-3] + (
            "AAA" if not pending.endswith("AAA") else "BBB"
        )
        clock.advance(60)
        assert await mfa.finish(broken, code_now(secret, clock)) is None
        reset = auth.issue_link(ann, "reset", ttl=timedelta(minutes=5))
        assert await mfa.finish(reset, code_now(secret, clock)) is None

        # valid code finishes once and login consumes it
        finished = await mfa.finish(
            pending, code_now(secret, clock), address=ADDRESS
        )
        assert finished is not None
        user, policy, proof = finished
        assert user.id == ann.id
        assert policy == "web"
        await auth.login(user, policy=policy, second_factor=proof)
        clock.advance(30)
        assert await mfa.finish(pending, code_now(secret, clock)) is None

        # recovery code finishes too
        ann = await Member.get(ann.id) or ann
        pending2 = await mfa.challenge(ann, policy="web")
        assert await mfa.finish(pending2, codes[0]) is not None

        # expires after 5 minutes
        pending3 = await mfa.challenge(ann, policy="web")
        clock.advance(301)
        assert await mfa.finish(pending3, code_now(secret, clock)) is None

        # disabled user cannot finish
        pending4 = await mfa.challenge(ann, policy="web")
        clock.advance(60)
        await ann.set({Member.is_active: False})
        assert await mfa.finish(pending4, code_now(secret, clock)) is None

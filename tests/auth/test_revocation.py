"""Credential revocation: tokens_valid_after boundary, reset_password revoke_tokens, and set_password keep."""

import base64
import hashlib
import hmac
import struct
from datetime import UTC, datetime, timedelta

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    MFA,
    AccessRefresh,
    Auth,
    Backend,
    Bearer,
    BearerTransport,
    Factor,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    PasswordHasher,
    RecoveryCode,
    RequestInfo,
    Secrets,
    Session,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.exceptions import TokenError, WrongCodeError
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
PASSWORD = "a long enough password"
NEW = "another long password"
SECRET = "a-secret-of-at-least-thirty-two-bytes!"
ISSUER = "https://api.example.com"


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def as_utc(dt: datetime | None) -> datetime:
    assert dt is not None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def auth(clock: Clock):
    instance = Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(
            jwt=JWTConfig(secret=SECRET, issuer=ISSUER, audience="api"),
            policies={
                "mobile": AccessRefresh(access_format="jwt"),
                "stored": AccessRefresh(),
                "web": Session(),
                "script": Bearer(),
            },
            backends=[Backend(BearerTransport(), JWTStrategy())],
        ),
        mfa=MFARealm.required(),
    )
    async with init(*instance.models, Factor, RecoveryCode):
        yield instance


@pytest.fixture
async def ann(auth: Auth[Account]) -> Account:
    return await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


async def reload_user(user: Account) -> Account:
    found = await Account.get(user.id)
    assert found is not None
    return found


async def password_is(auth: Auth[Account], candidate: str) -> bool:
    return await auth.authenticate("ann@example.com", candidate) is not None


def test_a_user_has_the_boundary_and_it_starts_empty() -> None:
    assert Account().tokens_valid_after is None


async def test_a_new_password_ends_the_jwt_issued_before_it(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert (await auth.identify(bearer(issued.token))).principal is not None
    clock.advance(10)
    await auth.set_password(ann, NEW)
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_the_boundary_is_stored_on_the_user_in_whole_seconds(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    clock.advance(10.7)
    await auth.set_password(ann, NEW)
    stored = (await reload_user(ann)).tokens_valid_after
    assert stored is not None
    stored_utc = as_utc(stored)
    assert stored_utc.microsecond == 0
    assert stored_utc == datetime.fromtimestamp(
        int(clock.now.timestamp()), UTC
    )


async def test_a_jwt_issued_after_the_change_works(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    clock.advance(10)
    await auth.set_password(ann, NEW)
    clock.advance(5)
    fresh = await auth.login(ann, policy="mobile")
    assert isinstance(fresh, Issued)
    assert (await auth.identify(bearer(fresh.token))).principal is not None


async def test_the_comparison_is_strict_and_a_second_wide(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    before = await auth.login(ann, policy="mobile")
    assert isinstance(before, Issued)
    clock.advance(1)
    same_second = await auth.login(ann, policy="mobile")
    assert isinstance(same_second, Issued)
    await auth.set_password(ann, NEW)
    assert (await auth.identify(bearer(before.token))).principal is None
    assert (
        await auth.identify(bearer(same_second.token))
    ).principal is not None


async def test_the_boundary_never_moves_back(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    clock.advance(100)
    await auth.set_password(ann, NEW)
    first = (await reload_user(ann)).tokens_valid_after
    clock.advance(-60)
    await auth.set_password(ann, "a third long password")
    second = (await reload_user(ann)).tokens_valid_after
    assert as_utc(second) == as_utc(first)


async def test_another_person_is_not_touched(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    bob = await auth.register(
        identifiers={"email": "bob@example.com"}, password=PASSWORD
    )
    issued = await auth.login(bob, policy="mobile")
    assert isinstance(issued, Issued)
    clock.advance(10)
    await auth.set_password(ann, NEW)
    assert (await auth.identify(bearer(issued.token))).principal is not None


async def test_a_reset_ends_the_api_tokens_by_default(
    auth: Auth[Account], ann: Account
) -> None:
    api = await auth.login(ann, policy="script")
    assert isinstance(api, Issued)
    assert await auth.lookup(api.token) is not None
    link = auth.issue_link(
        ann, "reset", ttl=timedelta(minutes=10), bind="password"
    )
    assert await auth.reset_password(link, NEW) is not None
    assert await auth.lookup(api.token) is None


async def test_a_reset_can_leave_the_api_tokens(
    auth: Auth[Account], ann: Account
) -> None:
    api = await auth.login(ann, policy="script")
    assert isinstance(api, Issued)
    link = auth.issue_link(
        ann, "reset", ttl=timedelta(minutes=10), bind="password"
    )
    await auth.reset_password(link, NEW, revoke_tokens=False)
    assert await auth.lookup(api.token) is not None


async def test_a_reset_ends_the_jwt_too(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    clock.advance(10)
    link = auth.issue_link(
        ann, "reset", ttl=timedelta(minutes=10), bind="password"
    )
    await auth.reset_password(link, NEW)
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_a_set_password_alone_keeps_the_api_tokens(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    api = await auth.login(ann, policy="script")
    assert isinstance(api, Issued)
    clock.advance(10)
    await auth.set_password(ann, NEW)
    assert await auth.lookup(api.token) is not None


async def test_keep_a_session_ends_the_other_sessions_only(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="web")
    phone = await auth.login(ann, policy="web")
    assert isinstance(mine, Issued)
    assert isinstance(phone, Issued)
    clock.advance(10)
    assert await auth.set_password(ann, NEW, keep=mine.token) is None
    assert await auth.lookup(mine.token) is not None
    assert await auth.lookup(phone.token) is None
    assert await password_is(auth, NEW)


async def test_without_keep_the_caller_ends_too(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="web")
    assert isinstance(mine, Issued)
    clock.advance(10)
    assert await auth.set_password(ann, NEW) is None
    assert await auth.lookup(mine.token) is None


async def test_keep_a_jwt_gives_the_caller_a_new_jwt_of_the_same_login(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    limit = TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ})
    mine = await auth.login(ann, policy="mobile", limit=limit)
    phone = await auth.login(ann, policy="mobile")
    assert isinstance(mine, Issued)
    assert isinstance(phone, Issued)
    clock.advance(10)
    fresh = await auth.set_password(ann, NEW, keep=mine.token)
    assert fresh is not None
    assert fresh.token != mine.token
    assert fresh.kind == "access"
    assert fresh.refresh_token is None
    assert (await auth.identify(bearer(mine.token))).principal is None
    found = (await auth.identify(bearer(fresh.token))).principal
    assert found is not None
    assert found.limit == limit
    assert found.method == "jwt"
    assert (await auth.identify(bearer(phone.token))).principal is None


async def test_the_new_jwt_has_the_login_the_policy_and_no_longer_life(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="mobile")
    assert isinstance(mine, Issued)
    before_principal = await auth.principal_for_jwt(mine.token)
    assert before_principal is not None
    before = before_principal.token
    assert isinstance(before, dict)

    clock.advance(10)
    fresh = await auth.set_password(ann, NEW, keep=mine.token)
    assert fresh is not None
    after_principal = await auth.principal_for_jwt(fresh.token)
    assert after_principal is not None
    after = after_principal.token
    assert isinstance(after, dict)

    assert after["sid"] == before["sid"]
    assert after["client_id"] == before["client_id"] == "mobile"
    assert after["sub"] == before["sub"]
    assert after["jti"] != before["jti"]
    assert after["exp"] == before["exp"]
    assert after["iat"] > before["iat"]
    assert fresh.expires_at is not None
    assert int(fresh.expires_at.timestamp()) == before["exp"]


async def test_keep_a_jwt_keeps_the_refresh_token_of_its_login(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="mobile")
    phone = await auth.login(ann, policy="mobile")
    assert isinstance(mine, Issued)
    assert isinstance(phone, Issued)
    clock.advance(10)
    await auth.set_password(ann, NEW, keep=mine.token)
    assert mine.refresh_token is not None
    assert phone.refresh_token is not None
    assert await auth.lookup(mine.refresh_token) is not None
    assert await auth.lookup(phone.refresh_token) is None


async def test_keep_leaves_the_api_tokens_as_before(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="web")
    api = await auth.login(ann, policy="script")
    assert isinstance(mine, Issued)
    assert isinstance(api, Issued)
    clock.advance(10)
    await auth.set_password(ann, NEW, keep=mine.token)
    assert await auth.lookup(api.token) is not None


async def test_the_new_jwt_works_in_the_second_of_the_change(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="mobile")
    assert isinstance(mine, Issued)
    fresh = await auth.set_password(ann, NEW, keep=mine.token)
    assert fresh is not None
    assert (await auth.identify(bearer(fresh.token))).principal is not None


@pytest.mark.parametrize(
    "case",
    ["garbage", "ended", "other person", "other person jwt", "stale jwt"],
)
async def test_a_keep_that_is_not_a_login_of_the_person_changes_nothing(
    case: str, auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="web")
    bob = await auth.register(
        identifiers={"email": "bob@example.com"}, password=PASSWORD
    )
    bobs = await auth.login(bob, policy="web")
    bobs_jwt = await auth.login(bob, policy="mobile")
    old_jwt = await auth.login(ann, policy="mobile")
    assert isinstance(mine, Issued)
    assert isinstance(bobs, Issued)
    assert isinstance(bobs_jwt, Issued)
    assert isinstance(old_jwt, Issued)
    clock.advance(10)
    if case == "ended":
        await auth.logout(mine.token)
    if case == "stale jwt":
        await auth.set_password(ann, "a first other password")
        clock.advance(10)
    keep = {
        "garbage": "not-a-token",
        "ended": mine.token,
        "other person": bobs.token,
        "other person jwt": bobs_jwt.token,
        "stale jwt": old_jwt.token,
    }[case]
    before = (await reload_user(ann)).tokens_valid_after
    other = await auth.login(ann, policy="web")
    assert isinstance(other, Issued)
    with pytest.raises(TokenError, match="not a valid login") as raised:
        await auth.set_password(ann, NEW, keep=keep)
    assert "Pass the secret of a session or token" in (
        raised.value.beanie_hint or ""
    )
    assert not await password_is(auth, NEW)
    assert await auth.lookup(other.token) is not None
    assert (await reload_user(ann)).tokens_valid_after == before
    assert await auth.lookup(bobs.token) is not None


async def test_keep_works_with_the_kinds_to_end(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="web")
    other = await auth.login(ann, policy="web")
    assert isinstance(mine, Issued)
    assert isinstance(other, Issued)
    clock.advance(10)
    await auth.set_password(ann, NEW, keep=mine.token, revoke=("session",))
    assert await auth.lookup(mine.token) is not None
    assert await auth.lookup(other.token) is None


@pytest.mark.parametrize("which", ["access", "refresh"])
async def test_keep_a_stored_token_keeps_the_whole_login(
    which: str, auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="stored")
    other = await auth.login(ann, policy="stored")
    assert isinstance(mine, Issued)
    assert isinstance(other, Issued)
    clock.advance(10)
    keep = mine.token if which == "access" else mine.refresh_token
    assert keep is not None
    assert await auth.set_password(ann, NEW, keep=keep) is None
    assert mine.refresh_token is not None
    assert await auth.lookup(mine.token) is not None
    assert await auth.lookup(mine.refresh_token) is not None
    assert await auth.lookup(other.token) is None
    assert other.refresh_token is not None
    assert await auth.lookup(other.refresh_token) is None


async def test_the_new_jwt_works_when_the_clock_went_back(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    first = await auth.login(ann, policy="mobile")
    assert isinstance(first, Issued)
    clock.advance(100)
    await auth.set_password(ann, NEW)
    mine = await auth.login(ann, policy="mobile")
    assert isinstance(mine, Issued)
    clock.advance(-20)
    fresh = await auth.set_password(
        ann, "a third long password", keep=mine.token
    )
    assert fresh is not None
    assert (await auth.identify(bearer(fresh.token))).principal is not None
    assert (await auth.identify(bearer(first.token))).principal is None


async def test_the_jwt_of_a_login_that_was_ended_is_not_kept(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="mobile")
    assert isinstance(mine, Issued)
    await auth.logout(mine.token)
    clock.advance(10)
    with pytest.raises(TokenError, match="not a valid login") as raised:
        await auth.set_password(ann, NEW, keep=mine.token)
    assert "Pass the secret of a session or token" in (
        raised.value.beanie_hint or ""
    )
    assert not await password_is(auth, NEW)


async def test_a_spent_refresh_token_is_not_kept(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="stored")
    assert isinstance(mine, Issued)
    assert mine.refresh_token is not None
    await auth.refresh(mine.refresh_token)
    clock.advance(10)
    with pytest.raises(TokenError, match="not a valid login") as raised:
        await auth.set_password(ann, NEW, keep=mine.refresh_token)
    assert "Pass the secret of a session or token" in (
        raised.value.beanie_hint or ""
    )
    assert not await password_is(auth, NEW)


def code_now(secret: str, clock: Clock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


async def enroll(
    mfa: MFA[Account], user: Account, clock: Clock
) -> tuple[str, list[str]]:
    enrollment = await mfa.begin_totp(user, password=PASSWORD)
    codes = await mfa.confirm_totp(user, code_now(enrollment.secret, clock))
    return enrollment.secret, codes


async def test_turning_the_factor_off_ends_the_jwt(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mfa = MFA(auth, issuer="Acme")
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    clock.advance(10)
    secret, _codes = await enroll(mfa, ann, clock)
    clock.advance(40)
    await mfa.disable(ann, code_now(secret, clock))
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_new_recovery_codes_end_the_jwt(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mfa = MFA(auth, issuer="Acme")
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    clock.advance(10)
    secret, _codes = await enroll(mfa, ann, clock)
    clock.advance(40)
    await mfa.new_recovery_codes(ann, code_now(secret, clock))
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_the_first_enrollment_keeps_the_jwt(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mfa = MFA(auth, issuer="Acme")
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    clock.advance(40)
    await enroll(mfa, ann, clock)
    assert (await auth.identify(bearer(issued.token))).principal is not None


async def test_a_wrong_code_changes_nothing(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mfa = MFA(auth, issuer="Acme")
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    clock.advance(10)
    await enroll(mfa, ann, clock)
    clock.advance(40)
    with pytest.raises(WrongCodeError, match="code") as caught:
        await mfa.disable(ann, "000000")
    assert caught.value.beanie_hint is not None
    assert "authenticator" in caught.value.beanie_hint
    assert (await auth.identify(bearer(issued.token))).principal is not None
    reloaded = await Account.get(ann.id)
    assert reloaded is not None
    assert reloaded.tokens_valid_after is None


async def test_an_inactive_person_keeps_nothing(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    mine = await auth.login(ann, policy="web")
    assert isinstance(mine, Issued)
    await ann.set({Account.is_active: False})
    clock.advance(10)
    with pytest.raises(TokenError, match="not a valid login") as raised:
        await auth.set_password(ann, NEW, keep=mine.token)
    assert "Pass the secret of a session or token" in (
        raised.value.beanie_hint or ""
    )

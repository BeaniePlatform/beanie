"""Secrets, key derivation by purpose, Signer rotation, and Auth signing setup."""

import base64
import hashlib
import hmac
import struct
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

import beanie.auth
from beanie.auth import (
    MFA,
    Auth,
    Factor,
    Identifier,
    Identifiers,
    LoginThrottle,
    MFARealm,
    PasswordHasher,
    RecoveryCode,
    Secrets,
    Session,
    Signer,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import AuthSetupError, BeanieError
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
NEW = "n" * 40
OLD = "o" * 40
OLDER = "d" * 40
OTHER = "x" * 40
PASSWORD = "a long enough password"
LONGER_PASSWORD = "another long enough password"


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


def refused_value(build, *words: str) -> None:
    with pytest.raises(ValidationError) as caught:
        build()
    for word in words:
        assert word in str(caught.value), (word, str(caught.value))


def refused(build, *words: str, hint_word: str) -> None:
    with pytest.raises(AuthSetupError) as caught:
        build()
    assert isinstance(caught.value, BeanieError)
    assert hint_word in (caught.value.beanie_hint or "")
    for word in words:
        assert word in str(caught.value), (word, str(caught.value))


def sign(signer: Signer, purpose: str = "reset", **extra) -> str:
    return signer.sign(
        purpose, "user-1", now=START, ttl=timedelta(hours=1), **extra
    )


def peek(signer: Signer, token: str, purpose: str = "reset"):
    return signer.peek(token, purpose, START + timedelta(minutes=1))


def flip(token: str) -> str:
    body, dot, signature = token.rpartition(".")
    tail = "AA" if signature[-2:] != "AA" else "BB"
    return body + dot + signature[:-2] + tail


def test_secrets_is_public_and_frozen() -> None:
    assert "Secrets" in beanie.auth.__all__
    found = Secrets(NEW)
    with pytest.raises(ValidationError):
        found.current = OLD


def test_previous_is_empty_by_default() -> None:
    found = Secrets(NEW)
    assert found.previous == ()


def test_text_and_bytes_are_both_accepted() -> None:
    found = Secrets(NEW.encode(), previous=(OLD, OLDER.encode()))
    assert len(found.previous) == 2


def test_the_secrets_are_not_in_the_repr_or_the_text() -> None:
    found = Secrets(NEW, previous=(OLD,))
    for shown in (repr(found), str(found)):
        assert NEW not in shown
        assert OLD not in shown


@pytest.mark.parametrize(
    "build",
    [
        lambda: Secrets("too short"),
        lambda: Secrets(""),
        lambda: Secrets(b""),
        lambda: Secrets("a" * 31),
        lambda: Secrets(b"b" * 31),
    ],
)
def test_a_current_secret_needs_32_bytes(build) -> None:
    refused_value(build, "32")


def test_every_previous_secret_needs_32_bytes_too() -> None:
    refused_value(lambda: Secrets(NEW, previous=("short",)), "previous", "32")


def test_the_length_counts_bytes() -> None:
    assert Secrets("a" * 32).current == b"a" * 32
    assert Secrets(bytes(range(32))).current == bytes(range(32))
    refused_value(lambda: Secrets("a" * 31), "32")
    refused_value(lambda: Secrets(bytes(range(31))), "32")


def test_previous_must_be_a_list_not_one_text() -> None:
    refused_value(lambda: Secrets(NEW, previous=OLD), "previous")
    refused_value(lambda: Secrets(NEW, previous=OLD.encode()), "previous")


@pytest.mark.parametrize("bad", [None, 5, 1.5, ["list"], object()])
def test_a_secret_must_be_text_or_bytes(bad) -> None:
    refused_value(lambda: Secrets(bad))
    refused_value(lambda: Secrets(NEW, previous=(bad,)), "previous")


def test_the_current_secret_may_not_stay_in_previous() -> None:
    refused_value(lambda: Secrets(NEW, previous=(OLD, NEW)), "previous")
    refused_value(lambda: Secrets(NEW, previous=(NEW.encode(),)), "previous")


def test_the_same_previous_secret_twice_is_refused() -> None:
    refused_value(lambda: Secrets(NEW, previous=(OLD, OLD)), "twice")


def test_a_list_and_a_tuple_of_previous_secrets_are_kept_the_same() -> None:
    assert (
        Secrets(NEW, previous=[OLD, OLDER]).previous
        == Secrets(NEW, previous=(OLD, OLDER)).previous
    )


def test_a_key_is_32_bytes_and_the_same_every_time() -> None:
    found = Secrets(NEW)
    assert len(found.derive("mfa.seal")) == 32
    assert found.derive("mfa.seal") == found.derive("mfa.seal")


def test_two_purposes_never_share_a_key() -> None:
    found = Secrets(NEW)
    labels = ["mfa.seal", "mfa.recovery", "link", "admin.csrf", "admin.login"]
    assert len({found.derive(label) for label in labels}) == len(labels)


def test_another_secret_gives_another_key() -> None:
    assert Secrets(NEW).derive("link") != Secrets(OLD).derive("link")


def test_the_key_is_not_the_secret_and_does_not_hold_it() -> None:
    key = Secrets(NEW).derive("link")
    assert key != NEW.encode()
    assert NEW.encode() not in key


def test_an_empty_label_is_refused() -> None:
    refused(lambda: Secrets(NEW).derive(""), "label", hint_word="purpose")


def test_derive_all_gives_the_current_key_first_then_the_previous_ones() -> (
    None
):
    found = Secrets(NEW, previous=(OLD, OLDER))
    keys = found.derive_all("link")
    assert keys == (
        Secrets(NEW).derive("link"),
        Secrets(OLD).derive("link"),
        Secrets(OLDER).derive("link"),
    )
    assert found.derive("link") == keys[0]


def test_a_signer_of_secrets_signs_with_the_current_secret() -> None:
    token = sign(Signer(Secrets(NEW, previous=(OLD,))))
    assert peek(Signer(Secrets(NEW)), token) is not None
    assert peek(Signer(Secrets(OLD)), token) is None


def test_a_link_signed_with_a_previous_secret_is_still_read() -> None:
    old_token = sign(Signer(Secrets(OLD)))
    rotated = Signer(Secrets(NEW, previous=(OLD,)))
    found = peek(rotated, old_token)
    assert found is not None
    assert found.subject == "user-1"


def test_any_of_several_previous_secrets_is_read() -> None:
    rotated = Signer(Secrets(NEW, previous=(OLD, OLDER)))
    assert peek(rotated, sign(Signer(Secrets(OLDER)))) is not None
    assert peek(rotated, sign(Signer(Secrets(OLD)))) is not None


def test_a_secret_that_is_in_none_of_them_is_not_read() -> None:
    rotated = Signer(Secrets(NEW, previous=(OLD,)))
    assert peek(rotated, sign(Signer(Secrets(OTHER)))) is None


def test_after_the_old_secret_is_taken_out_its_links_stop() -> None:
    old_token = sign(Signer(Secrets(OLD)))
    assert peek(Signer(Secrets(NEW, previous=(OLD,))), old_token)
    assert peek(Signer(Secrets(NEW)), old_token) is None


def test_the_purpose_still_keeps_links_apart_for_a_previous_secret() -> None:
    old_token = sign(Signer(Secrets(OLD)), purpose="reset")
    rotated = Signer(Secrets(NEW, previous=(OLD,)))
    assert peek(rotated, old_token, purpose="verify") is None


def test_a_damaged_signature_is_not_read_under_a_previous_secret() -> None:
    rotated = Signer(Secrets(NEW, previous=(OLD,)))
    assert peek(rotated, flip(sign(Signer(Secrets(OLD))))) is None


def test_an_expired_link_stays_expired_under_a_previous_secret() -> None:
    token = sign(Signer(Secrets(OLD)))
    rotated = Signer(Secrets(NEW, previous=(OLD,)))
    assert rotated.peek(token, "reset", START + timedelta(hours=2)) is None


class Clock:
    def __init__(self) -> None:
        self.now = START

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


async def enroll(
    mfa: MFA[Account], user: Account, clock: Clock
) -> tuple[str, list[str]]:
    enrollment = await mfa.begin_totp(user, password=PASSWORD)
    codes = await mfa.confirm_totp(user, code_now(enrollment.secret, clock))
    return enrollment.secret, codes


def make_auth(
    secrets: Secrets | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Auth[Account]:
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock or (lambda: START),
        secrets=secrets,
        throttle=LoginThrottle(slow_delay=0, per_address=10_000),
        tokens=TokenSettings(policies={"web": Session()}),
        mfa=MFARealm.required(),
    )


def test_auth_signs_when_it_has_secrets() -> None:
    assert make_auth().can_sign is False
    assert make_auth(secrets=Secrets(NEW)).can_sign is True


@pytest.mark.parametrize(
    "secret", ["x" * 32, b"x" * 32], ids=["text", "bytes"]
)
def test_auth_accepts_a_signing_secret_for_state(secret: str | bytes) -> None:
    auth = Auth(
        user_model=Account,
        secrets=Secrets(current=secret),
        mfa=MFARealm.required(),
    )
    state = auth.issue_state("test", "subject", ttl=timedelta(minutes=5))
    assert auth.can_sign
    assert auth.read_state(state, "test") == ("subject", {})


def test_secrets_must_be_a_secrets_not_a_text() -> None:
    refused(lambda: make_auth(secrets=NEW), "Secrets", hint_word="Secrets(")


async def test_a_reset_link_survives_a_rotation() -> None:
    old_auth = make_auth(secrets=Secrets(OLD))
    async with init(*old_auth.models):
        user = await old_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        link = old_auth.issue_link(
            user, "reset", ttl=timedelta(minutes=10), bind="password"
        )
        new_auth = make_auth(secrets=Secrets(NEW, previous=(OLD,)))
        done = await new_auth.reset_password(link, LONGER_PASSWORD)
        assert done is not None
        assert done.id == user.id


async def test_a_bound_reset_link_dies_when_the_old_secret_is_taken_out() -> (
    None
):
    old_auth = make_auth(secrets=Secrets(OLD))
    async with init(*old_auth.models):
        user = await old_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        link = old_auth.issue_link(
            user, "reset", ttl=timedelta(minutes=10), bind="password"
        )
        new_auth = make_auth(secrets=Secrets(NEW))
        assert await new_auth.reset_password(link, LONGER_PASSWORD) is None


async def test_a_link_made_after_the_rotation_is_signed_with_the_new_secret() -> (
    None
):
    new_auth = make_auth(secrets=Secrets(NEW, previous=(OLD,)))
    async with init(*new_auth.models):
        user = await new_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        link = new_auth.issue_link(
            user, "reset", ttl=timedelta(minutes=10), bind="password"
        )
        only_new = make_auth(secrets=Secrets(NEW))
        assert await only_new.reset_password(link, LONGER_PASSWORD) is not None


async def test_the_second_step_reads_what_the_old_secret_sealed() -> None:
    clock = Clock()
    old_auth = make_auth(secrets=Secrets(OLD), clock=clock)
    async with init(*old_auth.models, Factor, RecoveryCode):
        old = MFA(old_auth, issuer="Acme")
        user = await old_auth.register(
            identifiers={"email": "rot@example.com"}, password=PASSWORD
        )
        secret, codes = await enroll(old, user, clock)
        clock.advance(60)
        new = MFA(
            make_auth(secrets=Secrets(NEW, previous=(OLD,)), clock=clock),
            issuer="Acme",
        )
        assert await new.verify(user, code_now(secret, clock)) is True
        assert await new.verify(user, codes[0]) is True


async def test_a_right_code_seals_again_with_the_current_key() -> None:
    clock = Clock()
    old_auth = make_auth(secrets=Secrets(OLD), clock=clock)
    async with init(*old_auth.models, Factor, RecoveryCode):
        old = MFA(old_auth, issuer="Acme")
        user = await old_auth.register(
            identifiers={"email": "rot2@example.com"}, password=PASSWORD
        )
        secret, _codes = await enroll(old, user, clock)
        before_doc = await Factor.find_one({"user_id": user.id})
        assert before_doc is not None
        before = before_doc.sealed
        clock.advance(60)
        new = MFA(
            make_auth(secrets=Secrets(NEW, previous=(OLD,)), clock=clock),
            issuer="Acme",
        )
        assert await new.verify(user, code_now(secret, clock)) is True
        after_doc = await Factor.find_one({"user_id": user.id})
        assert after_doc is not None
        after = after_doc.sealed
        assert after.split(":")[1] != before.split(":")[1]
        alone = MFA(
            make_auth(secrets=Secrets(NEW), clock=clock), issuer="Acme"
        )
        clock.advance(30)
        assert await alone.verify(user, code_now(secret, clock)) is True


async def test_with_the_old_secret_taken_out_the_factor_is_unreadable() -> (
    None
):
    clock = Clock()
    old_auth = make_auth(secrets=Secrets(OLD), clock=clock)
    async with init(*old_auth.models, Factor, RecoveryCode):
        old = MFA(old_auth, issuer="Acme")
        user = await old_auth.register(
            identifiers={"email": "rot3@example.com"}, password=PASSWORD
        )
        secret, _codes = await enroll(old, user, clock)
        clock.advance(60)
        new = MFA(make_auth(secrets=Secrets(NEW), clock=clock), issuer="Acme")
        assert await new.verify(user, code_now(secret, clock)) is False


def test_the_second_step_needs_secrets_in_auth() -> None:
    clock = Clock()
    refused(
        lambda: MFA(make_auth(clock=clock), issuer="Acme"),
        "Secrets",
        hint_word="Secrets(",
    )

"""Signed links: Signer verification, magic links, password reset, and identifier verification."""

import asyncio
import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import pytest

from beanie.auth import (
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    Issued,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    Secrets,
    Session,
    Signer,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import AuthSetupError, WeakPasswordError
from beanie.fields import PydanticObjectId, Sensitive
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
SECRET = "a-secret-of-at-least-thirty-two-bytes!"
PASSWORD = "a long enough password"
NEW_PASSWORD = "another long enough password"


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def test_a_link_is_read_back() -> None:
    signer = Signer(Secrets(current=SECRET))
    token = signer.sign(
        "reset", "user-1", now=START, ttl=timedelta(hours=1), data={"a": 1}
    )
    payload = signer.peek(token, "reset", START)
    assert payload is not None
    assert payload.subject == "user-1"
    assert payload.data == {"a": 1}
    assert payload.purpose == "reset"
    assert payload.expires_at == START + timedelta(hours=1)


def test_a_link_does_not_look_like_a_jwt() -> None:
    token = Signer(Secrets(current=SECRET)).sign(
        "reset", "u", now=START, ttl=timedelta(hours=1)
    )
    assert token.startswith("bnl_")
    assert token.count(".") == 1


def test_a_link_of_one_purpose_is_no_link_of_another() -> None:
    signer = Signer(Secrets(current=SECRET))
    token = signer.sign("reset", "u", now=START, ttl=timedelta(hours=1))
    assert signer.peek(token, "verify", START) is None
    assert signer.peek(token, "reset", START) is not None


def test_another_secret_does_not_read_it() -> None:
    token = Signer(Secrets(current=SECRET)).sign(
        "reset", "u", now=START, ttl=timedelta(hours=1)
    )
    assert (
        Signer(Secrets(current="x" * 40)).peek(token, "reset", START) is None
    )


def test_a_link_ends() -> None:
    signer = Signer(Secrets(current=SECRET))
    token = signer.sign("reset", "u", now=START, ttl=timedelta(hours=1))
    assert signer.peek(token, "reset", START + timedelta(minutes=59))
    assert signer.peek(token, "reset", START + timedelta(hours=1)) is None


def test_a_changed_link_is_refused() -> None:
    signer = Signer(Secrets(current=SECRET))
    token = signer.sign("reset", "user-1", now=START, ttl=timedelta(hours=1))
    body, signature = token.split(".")
    other = signer.sign("reset", "user-2", now=START, ttl=timedelta(hours=1))
    other_body = other.split(".")[0]
    assert signer.peek(f"{other_body}.{signature}", "reset", START) is None
    tail = "BB" if signature.endswith("AA") else "AA"
    assert (
        signer.peek(f"{body}.{signature[:-2]}{tail}", "reset", START) is None
    )


@pytest.mark.parametrize(
    "bad",
    ["", "bnl_", "bnl_a.b", "garbage", "a.b.c", "bnl_!!!.???", "x" * 3000],
)
def test_garbage_is_refused(bad: str) -> None:
    assert Signer(Secrets(current=SECRET)).peek(bad, "reset", START) is None


def test_the_key_of_a_link_depends_on_its_purpose_not_only_on_the_payload() -> (
    None
):
    secrets = Secrets(current=SECRET)
    payload = {
        "p": "verify",
        "s": "u",
        "e": int((START + timedelta(hours=1)).timestamp()),
    }
    body = b64url(json.dumps(payload, separators=(",", ":")).encode())

    def link(purpose: str) -> str:
        key = secrets.derive(f"link:{purpose}")
        sig = hmac.new(key, body.encode(), hashlib.sha256).digest()
        return f"bnl_{body}.{b64url(sig)}"

    signer = Signer(secrets)
    assert signer.peek(link("verify"), "verify", START) is not None
    assert signer.peek(link("reset"), "verify", START) is None


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def sent() -> dict[str, list]:
    return {"reset": [], "verify": []}


@pytest.fixture
async def auth(clock: Clock, sent: dict[str, list]):
    instance = Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email(), Identifiers.username()],
        clock=clock,
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session(), "script": Bearer()}),
        links=LinkSettings(
            on_reset_requested=lambda user, token: sent["reset"].append(
                (user.id, token)
            ),
            on_verify_requested=lambda user, identifier, token: sent[
                "verify"
            ].append((user.id, identifier.value, token)),
        ),
        mfa=MFARealm.disabled(),
    )
    async with init(*instance.models):
        yield instance


@pytest.fixture
async def ann(auth: Auth[Account]) -> Account:
    return await auth.register(
        identifiers={"email": "ann@example.com", "username": "ann"},
        password=PASSWORD,
    )


async def test_links_need_a_secret() -> None:
    instance = Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        mfa=MFARealm.disabled(),
    )
    async with init(*instance.models):
        user = await instance.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        with pytest.raises(AuthSetupError, match="secret"):
            instance.issue_link(user, "magic", ttl=timedelta(minutes=10))


async def test_a_link_gives_back_its_user(
    auth: Auth[Account], ann: Account
) -> None:
    token = auth.issue_link(ann, "magic", ttl=timedelta(minutes=10))
    found = await auth.user_for_link(token, "magic")
    assert found is not None
    assert found.id == ann.id
    assert await auth.user_for_link(token, "other") is None


async def test_a_link_carries_data(auth: Auth[Account], ann: Account) -> None:
    token = auth.issue_link(
        ann, "invite", ttl=timedelta(days=1), data={"team": "blue"}
    )
    found = await auth.read_link(token, "invite")
    assert found is not None
    user, data = found
    assert user.id == ann.id
    assert data == {"team": "blue"}


async def test_a_link_ends_with_the_clock(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    token = auth.issue_link(ann, "magic", ttl=timedelta(minutes=10))
    clock.advance(minutes=11)
    assert await auth.user_for_link(token, "magic") is None


async def test_a_link_of_an_inactive_or_deleted_user_gives_nothing(
    auth: Auth[Account], ann: Account
) -> None:
    token = auth.issue_link(ann, "magic", ttl=timedelta(minutes=10))
    await ann.set({Account.is_active: False})
    assert await auth.user_for_link(token, "magic") is None
    await ann.set({Account.is_active: True})
    assert await auth.user_for_link(token, "magic") is not None
    await ann.delete()
    assert await auth.user_for_link(token, "magic") is None


async def test_a_magic_link_ends_with_the_next_login(
    auth: Auth[Account], ann: Account
) -> None:
    token = auth.issue_link(
        ann, "magic", ttl=timedelta(minutes=10), bind="last_login"
    )
    assert await auth.user_for_link(token, "magic") is not None
    await auth.login(ann, policy="web")
    assert await auth.user_for_link(token, "magic") is None


def test_password_state_stamp_depends_on_the_signing_secret() -> None:
    user = Account.model_construct(
        id=PydanticObjectId(),
        password_hash=Sensitive("synthetic stored state"),
    )
    stamps: list[str] = []
    for secret in (SECRET, "test-key" * 5):
        instance = Auth(
            user_model=Account,
            clock=lambda: START,
            secrets=Secrets(current=secret),
            mfa=MFARealm.disabled(),
        )
        link = instance.issue_link(
            user, "reset", ttl=timedelta(minutes=10), bind="password"
        )
        signer = Signer(Secrets(current=secret))
        payload = signer.peek(link, "reset", START)
        assert signer.peek(link, "verify", START) is None
        assert (
            signer.peek(link, "reset", START + timedelta(minutes=10)) is None
        )
        assert payload is not None
        assert payload.bind == "password"
        assert payload.stamp
        stamps.append(payload.stamp)

    assert len(set(stamps)) == 2


@pytest.mark.parametrize(
    "login", ["ann@example.com", "ANN@example.com", "ann"]
)
async def test_a_reset_request_calls_the_hook_with_a_link(
    auth: Auth[Account], ann: Account, sent: dict[str, list], login: str
) -> None:
    assert await auth.request_reset(login) is None
    assert len(sent["reset"]) == 1
    user_id, token = sent["reset"][0]
    assert user_id == ann.id
    found = await auth.user_for_link(token, "reset")
    assert found is not None
    assert found.id == ann.id


async def test_a_reset_request_for_an_unknown_name_says_nothing(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    assert await auth.request_reset("nobody@example.com") is None
    assert await auth.request_reset("") is None
    assert sent["reset"] == []


async def test_a_reset_request_for_an_inactive_user_says_nothing(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await ann.set({Account.is_active: False})
    await auth.request_reset("ann")
    assert sent["reset"] == []


async def test_a_legacy_unbound_reset_link_must_be_reissued(
    auth: Auth[Account], ann: Account, clock: Clock, sent: dict[str, list]
) -> None:
    legacy_link = Signer(Secrets(current=SECRET)).sign(
        "reset", str(ann.id), now=clock.now, ttl=timedelta(minutes=10)
    )
    old_hash = ann.password_hash

    assert await auth.reset_password(legacy_link, NEW_PASSWORD) is None
    account = await auth.find_user_by_id(ann.id)
    assert account is not None
    assert account.password_hash == old_hash

    await auth.request_reset("ann")
    assert len(sent["reset"]) == 1
    owner_id, replacement_link = sent["reset"][0]
    assert owner_id == ann.id
    updated = await auth.reset_password(replacement_link, NEW_PASSWORD)
    assert updated is not None
    assert updated.id == ann.id
    assert await auth.authenticate("ann", NEW_PASSWORD) is not None


async def test_reset_password_sets_it_and_ends_the_logins(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    session = await auth.login(ann, policy="web")
    script = await auth.login(ann, policy="script")
    assert isinstance(session, Issued)
    assert isinstance(script, Issued)
    await auth.request_reset("ann")
    token = sent["reset"][0][1]
    user = await auth.reset_password(token, NEW_PASSWORD)
    assert user is not None
    assert user.id == ann.id
    assert await auth.authenticate("ann", PASSWORD) is None
    assert await auth.authenticate("ann", NEW_PASSWORD) is not None
    assert await auth.lookup(session.token) is None
    assert await auth.lookup(script.token) is None


async def test_a_reset_link_works_once(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_reset("ann")
    token = sent["reset"][0][1]
    assert await auth.reset_password(token, NEW_PASSWORD) is not None
    assert await auth.reset_password(token, "a third long password") is None


async def test_a_reset_link_ends_when_the_password_changed_otherwise(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_reset("ann")
    token = sent["reset"][0][1]
    await auth.set_password(ann, "changed some other way")
    assert await auth.reset_password(token, NEW_PASSWORD) is None


async def test_a_weak_new_password_does_not_use_up_the_link(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_reset("ann")
    token = sent["reset"][0][1]
    with pytest.raises(WeakPasswordError, match="at least"):
        await auth.reset_password(token, "short")
    assert await auth.reset_password(token, NEW_PASSWORD) is not None


async def test_a_reset_link_is_no_magic_link(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_reset("ann")
    token = sent["reset"][0][1]
    assert await auth.user_for_link(token, "magic") is None


async def test_reset_with_a_garbage_link(
    auth: Auth[Account], ann: Account
) -> None:
    assert await auth.reset_password("garbage", NEW_PASSWORD) is None


async def test_a_verify_request_calls_the_hook(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_verification(ann, "email")
    assert len(sent["verify"]) == 1
    user_id, value, token = sent["verify"][0]
    assert (user_id, value) == (ann.id, "ann@example.com")
    assert token.startswith("bnl_")


async def test_verifying_marks_the_identifier(
    auth: Auth[Account], ann: Account, sent: dict[str, list], clock: Clock
) -> None:
    await auth.request_verification(ann, "email")
    token = sent["verify"][0][2]
    found = await auth.verify_identifier(token)
    assert found is not None
    assert (found.kind, found.value) == ("email", "ann@example.com")
    row = await AccountIdentifier.find_one({"kind": "email"})
    assert row is not None
    assert row.verified_at is not None
    assert row.verified_at.replace(tzinfo=UTC) == clock.now
    other = await AccountIdentifier.find_one({"kind": "username"})
    assert other is not None
    assert other.verified_at is None


async def test_a_verify_link_of_a_removed_identifier_gives_nothing(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_verification(ann, "email")
    token = sent["verify"][0][2]
    row = await AccountIdentifier.find_one({"kind": "email"})
    assert row is not None
    await row.delete()
    assert await auth.verify_identifier(token) is None


async def test_a_verify_link_is_no_reset_link(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_verification(ann, "email")
    token = sent["verify"][0][2]
    assert await auth.reset_password(token, NEW_PASSWORD) is None


async def test_request_verification_of_an_unknown_kind(
    auth: Auth[Account], ann: Account
) -> None:
    with pytest.raises(AuthSetupError, match="phone"):
        await auth.request_verification(ann, "phone")


async def test_a_reset_link_works_once_also_for_concurrent_requests(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_reset("ann")
    link = sent["reset"][0][1]
    passwords = [f"{NEW_PASSWORD}-{index}" for index in range(5)]

    results = await asyncio.gather(
        *(auth.reset_password(link, password) for password in passwords)
    )

    winners = [i for i, user in enumerate(results) if user is not None]
    assert len(winners) == 1
    winner = passwords[winners[0]]
    assert await auth.authenticate("ann", winner) is not None
    for index, password in enumerate(passwords):
        if index != winners[0]:
            assert await auth.authenticate("ann", password) is None


async def test_a_refused_reset_does_not_end_the_logins_of_the_new_password(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await auth.request_reset("ann")
    link = sent["reset"][0][1]
    updated = await auth.reset_password(link, NEW_PASSWORD)
    assert updated is not None
    session = await auth.login(updated, policy="web")
    assert isinstance(session, Issued)
    assert await auth.reset_password(link, f"{NEW_PASSWORD}-again") is None
    assert await auth.lookup(session.token) is not None


async def test_a_reset_works_for_a_user_without_a_password_hash(
    auth: Auth[Account], ann: Account, sent: dict[str, list]
) -> None:
    await ann.set({Account.password_hash: None})
    await auth.request_reset("ann")
    link = sent["reset"][0][1]

    user = await auth.reset_password(link, NEW_PASSWORD)

    assert user is not None
    assert await auth.authenticate("ann", NEW_PASSWORD) is not None
    assert await auth.reset_password(link, f"{NEW_PASSWORD}-again") is None

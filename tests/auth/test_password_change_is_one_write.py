"""A password change writes the user row once: the new hash and the boundary
that ends the JWT access tokens go in one write, so a write that fails leaves
both fields as they were and never a new password with the old tokens still
valid."""

import contextlib

import pytest

from beanie.actions import Update, before_event
from beanie.auth import (
    Auth,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    Secrets,
    User,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "the first password 1"
SECRET = "a secret of more than thirty-two bytes"

HOOK = {"calls": 0, "fail_on": 0}


class GuardedAccount(User):
    class Settings:
        name = "reset_guarded_accounts"

    @before_event(Update)
    def fail_when_told(self) -> None:
        HOOK["calls"] += 1
        if HOOK["calls"] == HOOK["fail_on"]:
            raise RuntimeError("the hook of the user fails")


@pytest.fixture(autouse=True)
def clean_hook():
    HOOK.update(calls=0, fail_on=0)
    yield
    HOOK.update(calls=0, fail_on=0)


def new_auth() -> tuple[Auth, list]:
    links: list[str] = []
    auth = Auth(
        user_model=GuardedAccount,
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        links=LinkSettings(
            on_reset_requested=lambda user, link: links.append(link)
        ),
        mfa=MFARealm.disabled(),
    )
    return auth, links


async def registered(auth: Auth, links: list) -> tuple[User, str]:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    await auth.request_reset("ann@example.com")
    HOOK["calls"] = 0
    return user, links[-1]


async def fields_of(user: User, old_hash: str) -> tuple[bool, bool]:
    """Whether the password changed and whether the boundary of the tokens
    was set, read from the row."""
    row = await GuardedAccount.get_pymongo_collection().find_one(
        {"_id": user.id}
    )
    return (
        row["password_hash"] != old_hash,
        row.get("tokens_valid_after") is not None,
    )


@pytest.mark.parametrize("fail_on", [1, 2])
async def test_a_failing_reset_leaves_both_fields_old_or_both_new(fail_on):
    auth, links = new_auth()
    async with init(*auth.models):
        user, link = await registered(auth, links)
        old_hash = user.password_hash
        HOOK["fail_on"] = fail_on

        with contextlib.suppress(RuntimeError):
            await auth.reset_password(link, "the new password 2")

        changed, bounded = await fields_of(user, old_hash)
        assert changed == bounded


@pytest.mark.parametrize("fail_on", [1, 2])
async def test_a_failing_set_password_leaves_both_fields_old_or_both_new(
    fail_on,
):
    auth, links = new_auth()
    async with init(*auth.models):
        user, _ = await registered(auth, links)
        old_hash = user.password_hash
        HOOK["fail_on"] = fail_on

        with contextlib.suppress(RuntimeError):
            await auth.set_password(user, "the new password 2")

        changed, bounded = await fields_of(user, old_hash)
        assert changed == bounded

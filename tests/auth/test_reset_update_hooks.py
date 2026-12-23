"""The Update hooks of the user model run when `Auth.reset_password` writes the
new password: the before hook on every try that reaches the write, the after
hook only when the password was written."""

import asyncio
import threading

import pytest

from beanie.actions import Update, after_event, before_event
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

CALLS: list[str] = []


class WatchedAccount(User):
    class Settings:
        name = "reset_watched_accounts"

    @before_event(Update)
    def note_before(self) -> None:
        CALLS.append("before")

    @after_event(Update)
    def note_after(self) -> None:
        CALLS.append("after")


class GatedHasher(PasswordHasher):
    """A real hasher that waits in the hash until the test lets it go (so
    the test can do something to the row between the read of the user and
    the write)."""

    def __init__(self) -> None:
        super().__init__(scrypt_n=2**12)
        self.gated = False
        self.inside = threading.Event()
        self.go = threading.Event()

    def hash(self, password: str) -> str:
        if self.gated:
            self.inside.set()
            assert self.go.wait(20), "the test never released the hasher"
        return super().hash(password)


def new_auth(hasher: PasswordHasher) -> tuple[Auth, list]:
    links: list[str] = []
    auth = Auth(
        user_model=WatchedAccount,
        hasher=hasher,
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
    CALLS.clear()
    return user, links[-1]


@pytest.fixture(autouse=True)
def clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


async def test_a_good_reset_runs_the_update_hooks_once():
    auth, links = new_auth(GatedHasher())
    async with init(*auth.models):
        _, link = await registered(auth, links)

        result = await auth.reset_password(link, "the new password 2")

        assert result is not None
        # one write of the user row: the new hash and the boundary that ends
        # the JWTs (`tokens_valid_after`) go together
        assert CALLS == ["before", "after"]


async def test_a_lost_reset_runs_the_before_hook_but_not_the_after_hook():
    hasher = GatedHasher()
    auth, links = new_auth(hasher)
    async with init(*auth.models):
        user, link = await registered(auth, links)
        hasher.gated = True
        task = asyncio.create_task(
            auth.reset_password(link, "the new password 2")
        )
        assert await asyncio.to_thread(hasher.inside.wait, 20)
        # another request changed the password while this one was hashing
        await WatchedAccount.get_pymongo_collection().update_one(
            {"_id": user.id}, {"$set": {"password_hash": "another"}}
        )
        hasher.go.set()

        result = await task

        assert result is None
        assert CALLS == ["before"]


async def test_a_link_that_is_used_up_runs_no_hook():
    auth, links = new_auth(GatedHasher())
    async with init(*auth.models):
        _, link = await registered(auth, links)
        assert await auth.reset_password(link, "the new password 2")
        CALLS.clear()

        result = await auth.reset_password(link, "the new password 3")

        assert result is None
        assert CALLS == []

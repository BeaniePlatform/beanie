"""`Auth.reset_password` for a user who is deleted between the read of the link
and the write gives None, like a link that is no good."""

import asyncio
import threading

import pytest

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


class Account(User):
    class Settings:
        name = "reset_accounts"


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


def new_auth(
    user_model: type[User], hasher: PasswordHasher
) -> tuple[Auth, list]:
    links: list[str] = []
    auth = Auth(
        user_model=user_model,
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
    return user, links[-1]


async def gated_reset(auth, hasher, link, between):
    """Start a reset, run `between` while the hasher holds it, let it end."""
    hasher.gated = True
    task = asyncio.create_task(auth.reset_password(link, "the new password 2"))
    assert await asyncio.to_thread(hasher.inside.wait, 20)
    await between()
    hasher.go.set()
    return await task


async def test_a_user_deleted_during_the_reset_gives_none():
    hasher = GatedHasher()
    auth, links = new_auth(Account, hasher)
    async with init(*auth.models):
        user, link = await registered(auth, links)

        async def delete_the_user():
            await Account.get_pymongo_collection().delete_one({"_id": user.id})

        result = await gated_reset(auth, hasher, link, delete_the_user)

        assert result is None

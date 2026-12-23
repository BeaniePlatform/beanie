"""`Auth.reset_password` for a user model with a revision: a write to the row
that has nothing to do with the password does not stop a good reset."""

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


class RevisedAccount(User):
    nickname: str | None = None

    class Settings:
        name = "reset_revised_accounts"
        use_revision = True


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


async def test_a_write_to_a_revision_row_does_not_stop_a_good_reset():
    hasher = GatedHasher()
    auth, links = new_auth(RevisedAccount, hasher)
    async with init(*auth.models):
        user, link = await registered(auth, links)
        first = await RevisedAccount.get(user.id)
        revisions = [first.beanie_state.revision_id]

        async def an_unrelated_write():
            other = await RevisedAccount.get(user.id)
            await other.set({RevisedAccount.nickname: "Annie"})
            revisions.append(other.beanie_state.revision_id)

        result = await gated_reset(auth, hasher, link, an_unrelated_write)

        stored = await RevisedAccount.get(user.id)
        revisions.append(stored.beanie_state.revision_id)
        assert result is not None
        assert await auth.authenticate("ann@example.com", PASSWORD) is None
        assert (
            await auth.authenticate("ann@example.com", "the new password 2")
            is not None
        )
        # the write of the other program is kept and every write moved the
        # revision: before, after the unrelated write, after the reset
        assert stored.nickname == "Annie"
        assert len(set(revisions)) == 3
        assert None not in revisions

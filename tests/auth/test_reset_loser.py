"""`Auth.reset_password` with a link that was already redeemed: the second
request writes nothing and ends no login, also when it is only held back while
the first one finishes."""

import asyncio
import threading

import pytest

from beanie.auth import (
    Auth,
    Issued,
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
        name = "reset_loser_accounts"


class HeldHasher(PasswordHasher):
    """A real hasher that waits in the hash of one chosen password until the
    test lets it go (so one request is held between the read of the user and
    the write while another one runs through)."""

    def __init__(self) -> None:
        super().__init__(scrypt_n=2**12)
        self.held_password: str | None = None
        self.inside = threading.Event()
        self.go = threading.Event()

    def hash(self, password: str) -> str:
        if password == self.held_password:
            self.inside.set()
            assert self.go.wait(20), "the test never released the hasher"
        return super().hash(password)


def new_auth(hasher: PasswordHasher) -> tuple[Auth, list]:
    links: list[str] = []
    auth = Auth(
        user_model=Account,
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


async def login(auth: Auth, user: User) -> Issued:
    issued = await auth.login(user, policy="web")
    assert isinstance(issued, Issued)
    return issued


async def stored_row(user: User) -> dict:
    row = await Account.get_pymongo_collection().find_one({"_id": user.id})
    assert row is not None
    return row


async def test_a_used_link_writes_nothing_and_ends_no_login():
    auth, links = new_auth(PasswordHasher(scrypt_n=2**12))
    async with init(*auth.models):
        user, link = await registered(auth, links)
        updated = await auth.reset_password(link, "the new password 0")
        assert updated is not None
        await login(auth, updated)
        row_before = await stored_row(user)

        result = await auth.reset_password(link, "the new password 1")

        assert result is None
        assert await stored_row(user) == row_before
        assert len(await auth.tokens(user)) == 1
        assert (
            await auth.authenticate("ann@example.com", "the new password 0")
            is not None
        )


async def test_two_requests_at_once_end_an_existing_login_once():
    auth, links = new_auth(PasswordHasher(scrypt_n=2**12))
    async with init(*auth.models):
        user, link = await registered(auth, links)
        await login(auth, user)
        assert len(await auth.tokens(user)) == 1

        results = await asyncio.gather(
            auth.reset_password(link, "the new password 0"),
            auth.reset_password(link, "the new password 1"),
        )

        winner = results.index(next(r for r in results if r is not None))
        assert sum(result is not None for result in results) == 1
        assert await auth.tokens(user) == []
        assert (
            await auth.authenticate(
                "ann@example.com", f"the new password {winner}"
            )
            is not None
        )
        assert (
            await auth.authenticate(
                "ann@example.com", f"the new password {1 - winner}"
            )
            is None
        )


async def test_a_request_that_loses_after_the_winner_is_done_ends_no_new_login():
    hasher = HeldHasher()
    auth, links = new_auth(hasher)
    async with init(*auth.models):
        user, link = await registered(auth, links)
        hasher.held_password = "the loser password 1"
        loser = asyncio.create_task(
            auth.reset_password(link, "the loser password 1")
        )
        assert await asyncio.to_thread(hasher.inside.wait, 20)

        winner = await auth.reset_password(link, "the winner password 1")
        assert winner is not None
        await login(auth, winner)
        row_before = await stored_row(user)
        hasher.go.set()
        result = await loser

        assert result is None
        assert await stored_row(user) == row_before
        assert len(await auth.tokens(user)) == 1
        assert (
            await auth.authenticate("ann@example.com", "the winner password 1")
            is not None
        )
        assert (
            await auth.authenticate("ann@example.com", "the loser password 1")
            is None
        )

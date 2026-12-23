"""`Auth.reset_password` with one link at the same time: exactly one request
wins, also for a user model with a revision."""

import asyncio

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


class RevisedAccount(User):
    class Settings:
        name = "reset_revised_accounts"
        use_revision = True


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


async def test_two_requests_with_one_link_give_one_winner():
    hasher = PasswordHasher(scrypt_n=2**12)
    auth, links = new_auth(Account, hasher)
    async with init(*auth.models):
        _, link = await registered(auth, links)

        results = await asyncio.gather(
            auth.reset_password(link, "the new password 0"),
            auth.reset_password(link, "the new password 1"),
        )

        assert sum(result is not None for result in results) == 1
        winner = results.index(next(r for r in results if r is not None))
        assert await auth.authenticate("ann@example.com", PASSWORD) is None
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


async def test_the_lost_race_of_a_revision_row_still_has_one_winner():
    hasher = PasswordHasher(scrypt_n=2**12)
    auth, links = new_auth(RevisedAccount, hasher)
    async with init(*auth.models):
        _, link = await registered(auth, links)

        results = await asyncio.gather(
            auth.reset_password(link, "the new password 0"),
            auth.reset_password(link, "the new password 1"),
        )

        assert sum(result is not None for result in results) == 1

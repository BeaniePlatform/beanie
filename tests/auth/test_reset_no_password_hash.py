"""`Auth.reset_password` for a user without a password hash (one who signed up
with a provider): one link at the same time still has exactly one winner."""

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
        name = "reset_no_hash_accounts"


def new_auth() -> tuple[Auth, list]:
    links: list[str] = []
    auth = Auth(
        user_model=Account,
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        links=LinkSettings(
            on_reset_requested=lambda user, link: links.append(link)
        ),
        mfa=MFARealm.disabled(),
    )
    return auth, links


async def test_two_requests_for_a_user_without_a_hash_give_one_winner():
    auth, links = new_auth()
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await user.set({Account.password_hash: None})
        await auth.request_reset("ann@example.com")
        link = links[-1]

        results = await asyncio.gather(
            auth.reset_password(link, "the new password 0"),
            auth.reset_password(link, "the new password 1"),
        )

        assert sum(result is not None for result in results) == 1
        winner = results.index(next(r for r in results if r is not None))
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
        assert await auth.reset_password(link, "the new password 2") is None

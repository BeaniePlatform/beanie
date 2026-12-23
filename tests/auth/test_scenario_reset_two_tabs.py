"""The story of a reset link: a person opens the link in two browser tabs and
submits both at once. The first wins, the second is told the link is no good,
the logins on both devices end and a new login works."""

import asyncio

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

pytestmark = pytest.mark.scenario

OLD_PASSWORD = "the old password 1"
SECRET = "a secret of more than thirty-two bytes"


class Account(User):
    class Settings:
        name = "reset_two_tabs_accounts"


async def test_two_tabs_submit_one_reset_link_at_once():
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
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=OLD_PASSWORD
        )
        phone = await auth.login(user, policy="web")
        laptop = await auth.login(user, policy="web")
        assert isinstance(phone, Issued)
        assert isinstance(laptop, Issued)
        assert len(await auth.tokens(user)) == 2

        await auth.request_reset("ann@example.com")
        link = links[-1]
        results = await asyncio.gather(
            auth.reset_password(link, "the tab password 0"),
            auth.reset_password(link, "the tab password 1"),
        )

        assert sum(result is not None for result in results) == 1
        winner = results.index(next(r for r in results if r is not None))
        loser = 1 - winner
        assert await auth.authenticate("ann@example.com", OLD_PASSWORD) is None
        assert (
            await auth.authenticate(
                "ann@example.com", f"the tab password {loser}"
            )
            is None
        )
        winning = await auth.authenticate(
            "ann@example.com", f"the tab password {winner}"
        )
        assert winning is not None
        assert await auth.tokens(user) == []
        fresh = await auth.login(winning, policy="web")
        assert isinstance(fresh, Issued)
        assert len(await auth.tokens(user)) == 1

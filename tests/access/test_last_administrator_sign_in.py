"""The last administrator is a person who can sign in: one with a password, a
linked identity or an active token, and who is active. Someone who holds the
role but cannot sign in is not protected and protects nobody.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import LAST_ADMINISTRATOR, Accounts
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

PASSWORD = "a long password 1"
NOW = dt.datetime(2026, 11, 13, 12, 0, tzinfo=dt.UTC)
VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


class _Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> dt.datetime:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
async def accounts(clock: _Clock) -> AsyncIterator[Accounts]:
    async with scratch_database("acc_sign_in") as db:
        found = Accounts(db, clock=clock)
        await found._start()
        await found.create_role(VIEWER)
        yield found


async def _deactivate(accounts: Accounts, name: str) -> None:
    doc = await accounts.auth.find_user("username", name)
    await doc.set({"is_active": False})


async def test_an_administrator_without_a_way_to_sign_in_does_not_count(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    assert await accounts.admin_count() == 1
    with pytest.raises(AccessError) as refused:
        await accounts.delete_user_keeping_an_administrator("ann")
    assert refused.value.args[0] == LAST_ADMINISTRATOR
    assert [u.name for u in await accounts.users()] == ["ann", "bot"]


async def test_an_administrator_with_a_token_counts(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token("bot", "ci")
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    assert await accounts.admin_count() == 2
    await accounts.delete_user_keeping_an_administrator("ann")
    assert [u.name for u in await accounts.users()] == ["bot"]


async def test_an_administrator_whose_only_token_ran_out_does_not_count(
    accounts: Accounts, clock: _Clock
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token(
        "bot", "ci", expires=NOW.date() + dt.timedelta(days=1)
    )
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    clock.now = NOW + dt.timedelta(days=3)
    assert await accounts.admin_count() == 1


async def test_an_inactive_administrator_does_not_count(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bob", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    await _deactivate(accounts, "bob")
    assert await accounts.admin_count() == 1
    with pytest.raises(AccessError) as refused:
        await accounts.set_roles_keeping_an_administrator("ann", [VIEWER.name])
    assert refused.value.args[0] == LAST_ADMINISTRATOR


async def test_an_administrator_who_cannot_sign_in_may_be_removed(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.delete_user_keeping_an_administrator("bot")
    await accounts.create_user("eve", [ADMINISTRATOR.name])
    await accounts.set_roles_keeping_an_administrator("eve", [VIEWER.name])
    assert (await accounts.get_user("eve")).roles == ("viewer",)
    assert await accounts.admin_count() == 1


async def test_an_administrator_keeps_the_role_when_the_roles_are_set_again(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.set_roles_keeping_an_administrator(
        "ann", [ADMINISTRATOR.name, VIEWER.name]
    )
    assert (await accounts.get_user("ann")).roles == ("admin", "viewer")

"""Concurrent demotion or deletion of the last two administrators never leaves
the server without an administrator.
"""

from __future__ import annotations

import asyncio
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

VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)
EDITOR = AccessRole(
    name="editor",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
)
MANAGER = AccessRole(
    name="manager",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights={Right.READ, Right.MANAGE_USERS, Right.MANAGE_ROLES},
)


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_race") as db:
        found = Accounts(db)
        await found._start()
        await found.create_role(VIEWER)
        await found.create_role(EDITOR)
        yield found


async def test_two_changes_of_the_last_two_administrators_leave_one(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [ADMINISTRATOR.name], password="a long password 1"
    )
    await accounts.create_user(
        "bob", [ADMINISTRATOR.name], password="a long password 2"
    )
    done = await asyncio.gather(
        accounts.set_roles_keeping_an_administrator("ann", [VIEWER.name]),
        accounts.set_roles_keeping_an_administrator("bob", [VIEWER.name]),
        return_exceptions=True,
    )
    refused = [d for d in done if isinstance(d, AccessError)]
    assert refused, done
    assert all(LAST_ADMINISTRATOR in str(d) for d in refused), done
    assert await accounts.admin_count() >= 1


async def test_a_change_that_leaves_an_administrator_is_kept(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [ADMINISTRATOR.name], password="a long password 1"
    )
    await accounts.create_user(
        "bob", [ADMINISTRATOR.name], password="a long password 2"
    )
    await accounts.set_roles_keeping_an_administrator("ann", [VIEWER.name])
    assert (await accounts.get_user("ann")).roles == ("viewer",)


async def test_the_last_administrator_is_refused_by_the_first_check(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [ADMINISTRATOR.name], password="a long password 1"
    )
    with pytest.raises(AccessError, match=LAST_ADMINISTRATOR):
        await accounts.set_roles_keeping_an_administrator("ann", [VIEWER.name])
    assert (await accounts.get_user("ann")).roles == ("admin",)


async def test_two_removals_of_the_last_two_administrators_leave_one(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [ADMINISTRATOR.name], password="a long password 1"
    )
    await accounts.create_user(
        "bob", [ADMINISTRATOR.name], password="a long password 2"
    )
    done = await asyncio.gather(
        accounts.delete_user_keeping_an_administrator("ann"),
        accounts.delete_user_keeping_an_administrator("bob"),
        return_exceptions=True,
    )
    refused = [d for d in done if isinstance(d, AccessError)]
    assert refused, done
    assert all(LAST_ADMINISTRATOR in str(d) for d in refused), done
    assert await accounts.admin_count() >= 1


async def test_a_removal_that_leaves_an_administrator_is_done(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [ADMINISTRATOR.name], password="a long password 1"
    )
    await accounts.create_user(
        "bob", [ADMINISTRATOR.name], password="a long password 2"
    )
    await accounts.delete_user_keeping_an_administrator("ann")
    assert {u.name for u in await accounts.users()} == {"bob"}


async def test_the_last_administrator_is_not_removed(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [ADMINISTRATOR.name], password="a long password 1"
    )
    with pytest.raises(AccessError, match=LAST_ADMINISTRATOR):
        await accounts.delete_user_keeping_an_administrator("ann")
    assert [u.name for u in await accounts.users()] == ["ann"]


async def test_a_person_who_is_no_administrator_changes_role_freely(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [VIEWER.name], password="a long password 1"
    )
    await accounts.set_roles_keeping_an_administrator("ann", [EDITOR.name])
    assert (await accounts.get_user("ann")).roles == ("editor",)
    await accounts.delete_user_keeping_an_administrator("ann")
    assert await accounts.users() == []


async def test_a_role_that_manages_but_lacks_the_full_set_is_no_administrator(
    accounts: Accounts,
) -> None:
    await accounts.create_role(MANAGER)
    await accounts.create_user(
        "ann", [MANAGER.name], password="a long password 1"
    )
    await accounts.set_roles_keeping_an_administrator("ann", [VIEWER.name])
    assert (await accounts.get_user("ann")).roles == ("viewer",)

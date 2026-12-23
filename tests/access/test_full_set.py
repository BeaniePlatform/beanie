"""Administrator definition: holding the built-in `ADMINISTRATOR` role; no custom
role may hold the full set of named rights (`AccessRole.is_full_set`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Group, Right, every_right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import LAST_ADMINISTRATOR, Accounts
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

DATA = {r for r in Right if r.group is Group.DATA}
MANAGE = {Right.MANAGE_USERS, Right.MANAGE_ROLES, Right.MANAGE_TOKENS}
VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)
MANAGERS = AccessRole(
    name="managers",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights=DATA | MANAGE | {Right.ASSISTANT, Right.APPROVE_ACCOUNTS},
)


def test_every_right_follows_the_registry() -> None:
    assert every_right() == {
        r for r in Right if r.group in (Group.DATA, Group.TOOLS, Group.ADMIN)
    }


def test_a_role_with_every_right_on_all_collections_is_full_set() -> None:
    full = AccessRole(
        name="boss",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=every_right(),
        notebook_login="analysts",
    )
    assert full.is_full_set is True


def test_each_missing_right_breaks_the_full_set() -> None:
    for gone in every_right():
        role = AccessRole(
            name="almost",
            mode=Mode.FULL,
            collections=Collections.ALL,
            rights=every_right() - {gone},
            notebook_login=None if gone is Right.NOTEBOOK else "analysts",
        )
        assert role.is_full_set is False, gone


def test_selected_collections_is_not_the_full_set() -> None:
    role = AccessRole(
        name="scoped",
        mode=Mode.FULL,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights=every_right(),
        notebook_login="analysts",
    )
    assert role.is_full_set is False


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_full_set") as db:
        found = Accounts(db)
        await found._start()
        await found.create_role(VIEWER)
        await found.create_role(MANAGERS)
        await found.create_user(
            "root", [ADMINISTRATOR.name], password="a long password 1"
        )
        await found.create_user("mia", [MANAGERS.name])
        yield found


async def test_only_administrator_is_kept(accounts: Accounts) -> None:
    with pytest.raises(AccessError, match=LAST_ADMINISTRATOR) as caught_lower:
        await accounts.keep_an_administrator("root", [VIEWER.name])
    assert caught_lower.value.beanie_hint
    await accounts.keep_an_administrator("mia", [VIEWER.name])
    assert await accounts.admin_count() == 1

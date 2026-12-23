"""The right to use notebooks on roles: `Right.NOTEBOOK` stored in `AccessRole.rights`."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._role import effective
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_nb") as db:
        found = Accounts(db)
        await found._start()
        yield found


def test_administrator_holds_the_notebook_right() -> None:
    assert effective([ADMINISTRATOR]).holds(Right.NOTEBOOK) is True


async def test_a_role_with_the_right_keeps_it_and_its_mode_is_unchanged(
    accounts: Accounts,
) -> None:
    role = AccessRole(
        name="analyst",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    made = await accounts.create_role(role)
    assert Right.NOTEBOOK in made.rights
    assert made.mode is Mode.READ_ONLY
    again = await accounts.get_role("analyst")
    assert Right.NOTEBOOK in again.rights
    assert again.mode is Mode.READ_ONLY
    listed = {r.name: r for r in await accounts.roles()}
    assert Right.NOTEBOOK in listed["analyst"].rights


async def test_a_role_without_it_has_not(accounts: Accounts) -> None:
    await accounts.create_role(
        AccessRole(
            name="plain",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
        )
    )
    assert Right.NOTEBOOK not in (await accounts.get_role("plain")).rights


async def test_the_right_and_the_collection_list_do_not_mix(
    accounts: Accounts,
) -> None:
    made = await accounts.create_role(
        AccessRole(
            name="scoped",
            mode=Mode.NO_DELETE,
            collections=Collections.SELECTED,
            select=(Name("orders"),),
            rights={Right.READ, Right.NOTEBOOK, Right.MANAGE_USERS},
            notebook_login="analysts",
        )
    )
    assert made.select == (Name("orders"),)
    assert Right.NOTEBOOK in made.rights
    assert Right.MANAGE_USERS in made.rights
    assert made.mode is Mode.NO_DELETE

"""The right to approve new accounts: `Right.APPROVE_ACCOUNTS`, label
`Approve accounts`, granted only explicitly by enum member.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Group, Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._presets import PRESETS
from beanie.platform.access._role import effective
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_appr_r") as db:
        found = Accounts(db)
        await found._start()
        yield found


def test_the_right_has_its_name_label_and_group() -> None:
    assert Right.APPROVE_ACCOUNTS.value == "$admin:approve"
    assert Right.APPROVE_ACCOUNTS.label == "Approve accounts"
    assert Right.APPROVE_ACCOUNTS.group is Group.ADMIN


def test_a_role_holds_it_only_when_it_lists_it() -> None:
    approver = AccessRole(
        name="approver",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.APPROVE_ACCOUNTS},
    )
    plain = AccessRole(
        name="plain",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    assert effective([approver]).holds(Right.APPROVE_ACCOUNTS) is True
    assert effective([plain]).holds(Right.APPROVE_ACCOUNTS) is False


def test_administrator_and_no_non_admin_preset_hold_it() -> None:
    assert effective([ADMINISTRATOR]).holds(Right.APPROVE_ACCOUNTS) is True
    for item in PRESETS:
        assert Right.APPROVE_ACCOUNTS not in item.rights


async def test_a_role_is_given_the_right_by_member_and_keeps_it(
    accounts: Accounts,
) -> None:
    role = await accounts.create_role(
        AccessRole(
            name="approver",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.APPROVE_ACCOUNTS},
        )
    )
    assert Right.APPROVE_ACCOUNTS in role.rights
    assert (
        Right.APPROVE_ACCOUNTS in (await accounts.get_role("approver")).rights
    )

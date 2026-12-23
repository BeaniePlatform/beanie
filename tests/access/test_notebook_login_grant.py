"""Feature tests for comparing notebook_login when granting roles with Right.NOTEBOOK
in the shared Accounts path and Effective.problems. Real database, no mocks.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR, Role
from beanie.exceptions import PolicyError
from beanie.notebook import _right as right
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._role import effective
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

ORDERS_MANAGER = AccessRole(
    name="orders_manager",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights={
        Right.READ,
        Right.QUERY,
        Right.CREATE,
        Right.EDIT,
        Right.DELETE,
        Right.MANAGE_USERS,
        Right.NOTEBOOK,
    },
    notebook_login="orders_ro",
)
ORDERS_NOTEBOOK = AccessRole(
    name="orders_nb",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.NOTEBOOK},
    notebook_login="orders_ro",
)
INVENTORY_NOTEBOOK = AccessRole(
    name="inventory_nb",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.NOTEBOOK},
    notebook_login="inventory_ro",
)
PAYROLL_NOTEBOOK = AccessRole(
    name="payroll_nb",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.NOTEBOOK},
    notebook_login="payroll_rw",
)
PLAIN_MANAGER = AccessRole(
    name="plain_manager",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights={
        Right.READ,
        Right.QUERY,
        Right.CREATE,
        Right.EDIT,
        Right.DELETE,
        Right.MANAGE_USERS,
    },
)
VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ},
)


def _assert_login_mismatch_error(caught: PolicyError, login: str) -> None:
    assert login in caught.message
    assert "notebook login" in caught.message.lower()
    assert "notebook login" in caught.beanie_hint.lower()
    assert "administrator" in caught.beanie_hint.lower()


def _assert_not_holder_error(caught: PolicyError) -> None:
    assert right.NOT_A_HOLDER in caught.message
    assert "notebook" in caught.beanie_hint.lower()


def _assert_self_grant_error(caught: PolicyError) -> None:
    assert right.SELF_GRANT in caught.message
    assert "another person" in caught.beanie_hint.lower()


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_nb_grant") as db:
        found = Accounts(db)
        await found._start(indexes=True)
        for role in (
            ORDERS_MANAGER,
            ORDERS_NOTEBOOK,
            INVENTORY_NOTEBOOK,
            PAYROLL_NOTEBOOK,
            PLAIN_MANAGER,
            VIEWER,
        ):
            await found.create_role(role)
        yield found


# ------------------------------------------------------ Effective.problems


def test_effective_problems_rejects_mismatched_notebook_login() -> None:
    giver = effective([ORDERS_MANAGER])
    problems = giver.problems(PAYROLL_NOTEBOOK)
    assert problems != []
    assert any(
        "payroll_rw" in problem and "notebook login" in problem.lower()
        for problem in problems
    )
    assert giver.holds_all(PAYROLL_NOTEBOOK) is False


def test_effective_problems_rejects_non_holder_for_notebook_role() -> None:
    plain = effective([PLAIN_MANAGER])
    problems = plain.problems(ORDERS_NOTEBOOK)
    assert problems != []
    assert any("notebook" in problem.lower() for problem in problems)
    assert plain.holds_all(ORDERS_NOTEBOOK) is False


def test_effective_problems_allows_non_notebook_role() -> None:
    for giver in (effective([ORDERS_MANAGER]), effective([PLAIN_MANAGER])):
        assert giver.problems(VIEWER) == []
        assert giver.holds_all(VIEWER) is True


def test_effective_problems_allows_matching_notebook_login() -> None:
    giver = effective([ORDERS_MANAGER])
    assert giver.problems(ORDERS_NOTEBOOK) == []
    assert giver.holds_all(ORDERS_NOTEBOOK) is True


def test_effective_problems_allows_any_of_givers_multiple_notebook_logins() -> (
    None
):
    giver = effective([ORDERS_MANAGER, INVENTORY_NOTEBOOK])
    assert giver.problems(ORDERS_NOTEBOOK) == []
    assert giver.problems(INVENTORY_NOTEBOOK) == []
    problems = giver.problems(PAYROLL_NOTEBOOK)
    assert problems != []
    assert any(
        "payroll_rw" in problem and "notebook login" in problem.lower()
        for problem in problems
    )


def test_effective_problems_allows_administrator_any_notebook_login() -> None:
    giver = effective([ADMINISTRATOR])
    assert giver.problems(PAYROLL_NOTEBOOK) == []
    assert giver.holds_all(PAYROLL_NOTEBOOK) is True


# --------------------------------- shared Accounts.grant_problems / check_grant


def test_accounts_grant_problems_checks_notebook_login_and_non_notebook_roles() -> (
    None
):
    giver = effective([ORDERS_MANAGER])
    problems = Accounts.grant_problems(giver, PAYROLL_NOTEBOOK)
    assert problems != []
    assert any(
        "payroll_rw" in problem and "notebook login" in problem.lower()
        for problem in problems
    )
    assert Accounts.grant_problems(giver, ORDERS_NOTEBOOK) == []
    assert Accounts.grant_problems(giver, VIEWER) == []

    plain = effective([PLAIN_MANAGER])
    plain_problems = Accounts.grant_problems(plain, ORDERS_NOTEBOOK)
    assert plain_problems != []
    assert any("notebook" in problem.lower() for problem in plain_problems)
    assert Accounts.grant_problems(plain, VIEWER) == []

    assert (
        Accounts.grant_problems(effective([ADMINISTRATOR]), PAYROLL_NOTEBOOK)
        == []
    )


def test_accounts_check_grant_refuses_mismatched_notebook_login_with_policy_error() -> (
    None
):
    giver = effective([ORDERS_MANAGER])
    with pytest.raises(PolicyError) as caught:
        Accounts.check_grant(giver, [PAYROLL_NOTEBOOK])
    _assert_login_mismatch_error(caught.value, "payroll_rw")


def test_accounts_check_grant_allows_non_notebook_role() -> None:
    Accounts.check_grant(effective([ORDERS_MANAGER]), [VIEWER])
    Accounts.check_grant(effective([PLAIN_MANAGER]), [VIEWER])


def test_accounts_grant_problems_and_check_grant_cover_admin_plain_and_rights() -> (
    None
):
    plain = effective([PLAIN_MANAGER])
    admin = effective([ADMINISTRATOR])
    custom = Role(name="custom_plain", rights={Right.READ})
    missing_custom = Role(name="custom_admin", rights={Right.MANAGE_ROLES})
    viewer_giver = effective([VIEWER])

    assert Accounts.grant_problems(admin, ADMINISTRATOR) == []
    assert any(
        "administrator" in problem
        for problem in Accounts.grant_problems(plain, ADMINISTRATOR)
    )
    assert Accounts.grant_problems(plain, custom) == []
    assert any(
        Right.MANAGE_ROLES.value in problem
        for problem in Accounts.grant_problems(plain, missing_custom)
    )

    Accounts.check_grant(admin, [ADMINISTRATOR])
    Accounts.check_grant(plain, [custom])

    for giver, targets in (
        (plain, [ADMINISTRATOR]),
        (plain, [missing_custom]),
        (viewer_giver, [PLAIN_MANAGER]),
    ):
        with pytest.raises(PolicyError) as caught:
            Accounts.check_grant(giver, targets)
        assert "do not hold" in caught.value.message
        assert "holds the rights" in caught.value.beanie_hint


def test_accounts_check_grant_refuses_non_holder_and_self_grant() -> None:
    plain = effective([PLAIN_MANAGER])
    with pytest.raises(PolicyError) as not_holder:
        Accounts.check_grant(plain, [ORDERS_NOTEBOOK])
    _assert_not_holder_error(not_holder.value)

    holder = effective([ORDERS_MANAGER])
    with pytest.raises(PolicyError) as self_grant:
        Accounts.check_grant(holder, [ORDERS_NOTEBOOK], to_me=True)
    _assert_self_grant_error(self_grant.value)


# ------------------------------ Accounts.create_user / set_roles with giver


async def test_create_user_refuses_mismatched_notebook_login(
    accounts: Accounts,
) -> None:
    giver = effective([ORDERS_MANAGER])
    with pytest.raises(PolicyError) as caught:
        await accounts.create_user("alice", ["payroll_nb"], giver=giver)
    _assert_login_mismatch_error(caught.value, "payroll_rw")
    assert "alice" not in {u.name for u in await accounts.users()}


async def test_plain_manager_cannot_grant_notebook_role_but_can_grant_viewer(
    accounts: Accounts,
) -> None:
    plain = effective([PLAIN_MANAGER])

    with pytest.raises(PolicyError) as create_caught:
        await accounts.create_user("alice", ["orders_nb"], giver=plain)
    _assert_not_holder_error(create_caught.value)
    assert "alice" not in {u.name for u in await accounts.users()}

    created = await accounts.create_user(
        "viewer_user", ["viewer"], giver=plain
    )
    assert created.roles == ("viewer",)

    with pytest.raises(PolicyError) as set_caught:
        await accounts.set_roles("viewer_user", ["orders_nb"], giver=plain)
    _assert_not_holder_error(set_caught.value)
    assert (await accounts.get_user("viewer_user")).roles == ("viewer",)

    with pytest.raises(PolicyError) as keep_caught:
        await accounts.set_roles_keeping_an_administrator(
            "viewer_user", ["orders_nb"], giver=plain
        )
    _assert_not_holder_error(keep_caught.value)
    assert (await accounts.get_user("viewer_user")).roles == ("viewer",)


async def test_set_roles_refuses_mismatched_notebook_login_and_self_grant(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bob", ["viewer"])
    await accounts.create_user("orders_boss", ["orders_manager"])
    giver = effective([ORDERS_MANAGER])

    with pytest.raises(PolicyError) as caught:
        await accounts.set_roles("bob", ["payroll_nb"], giver=giver)
    _assert_login_mismatch_error(caught.value, "payroll_rw")
    assert (await accounts.get_user("bob")).roles == ("viewer",)

    with pytest.raises(PolicyError) as kept:
        await accounts.set_roles_keeping_an_administrator(
            "bob", ["payroll_nb"], giver=giver
        )
    _assert_login_mismatch_error(kept.value, "payroll_rw")
    assert (await accounts.get_user("bob")).roles == ("viewer",)

    with pytest.raises(PolicyError) as self_set:
        await accounts.set_roles(
            "orders_boss", ["orders_nb"], giver=giver, to_me=True
        )
    _assert_self_grant_error(self_set.value)
    assert (await accounts.get_user("orders_boss")).roles == (
        "orders_manager",
    )

    with pytest.raises(PolicyError) as self_keep:
        await accounts.set_roles_keeping_an_administrator(
            "orders_boss", ["orders_nb"], giver=giver, to_me=True
        )
    _assert_self_grant_error(self_keep.value)
    assert (await accounts.get_user("orders_boss")).roles == (
        "orders_manager",
    )


async def test_non_admin_can_grant_matching_notebook_login_and_viewer_in_shared_accounts(
    accounts: Accounts,
) -> None:
    giver = effective([ORDERS_MANAGER])
    created = await accounts.create_user("carol", ["orders_nb"], giver=giver)
    assert created.roles == ("orders_nb",)

    await accounts.create_user("bob", ["viewer"], giver=giver)
    await accounts.set_roles("bob", ["orders_nb"], giver=giver)
    assert (await accounts.get_user("bob")).roles == ("orders_nb",)
    await accounts.set_roles("bob", ["viewer"], giver=giver)
    assert (await accounts.get_user("bob")).roles == ("viewer",)


async def test_non_admin_with_multiple_notebook_logins_can_grant_either_only(
    accounts: Accounts,
) -> None:
    giver = effective([ORDERS_MANAGER, INVENTORY_NOTEBOOK])
    first = await accounts.create_user("carol", ["orders_nb"], giver=giver)
    second = await accounts.create_user("dan", ["inventory_nb"], giver=giver)
    assert first.roles == ("orders_nb",)
    assert second.roles == ("inventory_nb",)

    with pytest.raises(PolicyError) as caught:
        await accounts.create_user("eve", ["payroll_nb"], giver=giver)
    _assert_login_mismatch_error(caught.value, "payroll_rw")
    assert "eve" not in {u.name for u in await accounts.users()}


async def test_administrator_can_grant_any_notebook_login(
    accounts: Accounts,
) -> None:
    giver = effective([ADMINISTRATOR])
    created = await accounts.create_user("dave", ["payroll_nb"], giver=giver)
    assert created.roles == ("payroll_nb",)

    await accounts.create_user("bob", ["viewer"])
    await accounts.set_roles("bob", ["payroll_nb"], giver=giver)
    assert (await accounts.get_user("bob")).roles == ("payroll_nb",)

"""Feature tests for Accounts role-assignment methods accepting role names (str) ONLY
and rejecting Role objects and non-string inputs. Real database, no mocks.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError, RoleNotFoundError
from beanie.executors import _accounts as executors_accounts
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access import _accounts as access_accounts
from beanie.platform.access._accounts import Accounts
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

PASSWORD = "a-long-password-for-role-names"

SUPPORT = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"),),
    rights={Right.READ, Right.CREATE, Right.EDIT},
)
ANALYSTS = AccessRole(
    name="analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_role_names") as db:
        found = Accounts(db)
        await found._start(indexes=True)
        await found.create_role(SUPPORT)
        await found.create_role(ANALYSTS)
        yield found


async def test_create_user_accepts_role_names_only(accounts: Accounts) -> None:
    created = await accounts.create_user(
        "ann", ["support", "analysts"], password=PASSWORD
    )
    assert created.roles == ("support", "analysts")
    assert (await accounts.get_user("ann")).roles == ("support", "analysts")

    admin_user = await accounts.create_user(
        "root", [ADMINISTRATOR.name], password=PASSWORD
    )
    assert admin_user.roles == ("admin",)


async def test_set_roles_and_admin_guard_accept_role_names(
    accounts: Accounts,
) -> None:
    await accounts.create_user("root", ["admin"], password=PASSWORD)
    await accounts.create_user("bob", ["support"])

    await accounts.set_roles("bob", ["analysts"])
    assert (await accounts.get_user("bob")).roles == ("analysts",)

    await accounts.set_roles_keeping_an_administrator(
        "bob", ["support", "analysts"]
    )
    assert (await accounts.get_user("bob")).roles == ("support", "analysts")

    with pytest.raises(AccessError) as last_admin:
        await accounts.keep_an_administrator("root", ["support"])
    assert "last administrator" in last_admin.value.message
    assert "administrator" in last_admin.value.beanie_hint.lower()

    await accounts.keep_an_administrator("root", ["admin", "support"])


async def test_set_roles_and_keeping_admin_use_known_mapping(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bob", ["support"])
    known = await accounts.roles_by_name()

    await accounts.set_roles("bob", ["analysts"], known=known)
    assert (await accounts.get_user("bob")).roles == ("analysts",)

    await accounts.set_roles_keeping_an_administrator(
        "bob", ["support"], known=known
    )
    assert (await accounts.get_user("bob")).roles == ("support",)

    subset = {"support": SUPPORT}
    with pytest.raises(RoleNotFoundError) as missing_set:
        await accounts.set_roles("bob", ["analysts"], known=subset)
    assert "'analysts'" in missing_set.value.message
    assert "roles:" in missing_set.value.beanie_hint.lower()
    assert (await accounts.get_user("bob")).roles == ("support",)

    with pytest.raises(RoleNotFoundError) as missing_keep:
        await accounts.set_roles_keeping_an_administrator(
            "bob", ["analysts"], known=subset
        )
    assert "'analysts'" in missing_keep.value.message
    assert "roles:" in missing_keep.value.beanie_hint.lower()
    assert (await accounts.get_user("bob")).roles == ("support",)


def _call_create_user(accounts: Accounts, roles: Any) -> Any:
    return accounts.create_user("ann", roles)


def _call_set_roles(accounts: Accounts, roles: Any) -> Any:
    return accounts.set_roles("bob", roles)


def _call_set_roles_keeping(accounts: Accounts, roles: Any) -> Any:
    return accounts.set_roles_keeping_an_administrator("bob", roles)


def _call_keep_admin(accounts: Accounts, roles: Any) -> Any:
    return accounts.keep_an_administrator("bob", roles)


@pytest.mark.parametrize(
    "call",
    [
        _call_create_user,
        _call_set_roles,
        _call_set_roles_keeping,
        _call_keep_admin,
    ],
)
@pytest.mark.parametrize(
    "bad_roles",
    [
        [SUPPORT],
        [ADMINISTRATOR],
        ["support", ANALYSTS],
        [123],
        [None],
    ],
)
async def test_role_objects_and_non_strings_are_refused(
    accounts: Accounts,
    call: Callable[[Accounts, Any], Any],
    bad_roles: Any,
) -> None:
    await accounts.create_user("bob", ["support"])
    with pytest.raises(AccessError) as caught:
        await call(accounts, bad_roles)
    assert "role names" in caught.value.message.lower()
    assert "role objects, not names" not in caught.value.message.lower()
    assert "roles=['" in caught.value.beanie_hint
    assert "Role object" not in caught.value.beanie_hint
    assert "get_role" not in caught.value.beanie_hint
    assert "ann" not in {u.name for u in await accounts.users()}
    assert (await accounts.get_user("bob")).roles == ("support",)


@pytest.mark.parametrize(
    "call",
    [
        _call_create_user,
        _call_set_roles,
        _call_set_roles_keeping,
        _call_keep_admin,
    ],
)
@pytest.mark.parametrize(
    "bad_roles, expected_text, expected_hint",
    [
        ("support", "list of role names", "roles=['"),
        ([], "at least one role", "roles=['"),
        ([""], "empty", "roles=['"),
        (["   "], "empty", "roles=['"),
        (["support", "support"], "'support'", "once"),
    ],
)
async def test_invalid_role_name_sequences_are_refused(
    accounts: Accounts,
    call: Callable[[Accounts, Any], Any],
    bad_roles: Any,
    expected_text: str,
    expected_hint: str,
) -> None:
    await accounts.create_user("bob", ["support"])
    with pytest.raises(AccessError) as caught:
        await call(accounts, bad_roles)
    assert expected_text in caught.value.message.lower()
    assert expected_hint in caught.value.beanie_hint.lower()
    assert "Role object" not in caught.value.beanie_hint
    assert "ann" not in {u.name for u in await accounts.users()}
    assert (await accounts.get_user("bob")).roles == ("support",)


@pytest.mark.parametrize(
    "call",
    [
        _call_create_user,
        _call_set_roles,
        _call_set_roles_keeping,
    ],
)
async def test_unknown_role_name_raises_role_not_found(
    accounts: Accounts,
    call: Callable[[Accounts, Any], Any],
) -> None:
    await accounts.create_user("bob", ["support"])
    with pytest.raises(RoleNotFoundError) as caught:
        await call(accounts, ["support", "ghost"])
    assert "'ghost'" in caught.value.message
    assert "roles:" in caught.value.beanie_hint.lower()
    assert "role create" in caught.value.beanie_hint.lower()
    assert "ann" not in {u.name for u in await accounts.users()}
    assert (await accounts.get_user("bob")).roles == ("support",)


def test_old_role_objects_helper_is_deleted() -> None:
    assert not hasattr(access_accounts, "role_objects")
    assert not hasattr(executors_accounts, "role_objects")

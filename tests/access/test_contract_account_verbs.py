"""Account hints and method verb contracts: `create`/`delete` for users and
roles, `revoke` for tokens (never `delete_token`).
"""

from __future__ import annotations

import ast
from collections.abc import AsyncIterator

import pytest

from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError, UserNotFoundError
from beanie.platform.access._accounts import Accounts
from tests.support.database import scratch_database
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

PACKAGE = REPOSITORY / "beanie"


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_verbs") as db:
        found = Accounts(db)
        await found._start()
        yield found


async def test_a_missing_user_hint_says_create(accounts: Accounts) -> None:
    with pytest.raises(UserNotFoundError) as refused:
        await accounts.get_user("nobody")
    assert refused.value.beanie_hint is not None
    assert (
        "Create one with `beanie mcp user create`" in refused.value.beanie_hint
    )


async def test_a_second_user_of_a_name_says_remove_it_first(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [ADMINISTRATOR.name])
    with pytest.raises(AccessError) as refused:
        await accounts.create_user("ann", [ADMINISTRATOR.name])
    assert "Remove it first" in str(refused.value)


async def test_a_built_in_role_hint_says_create_a_role(
    accounts: Accounts,
) -> None:
    with pytest.raises(AccessError) as refused:
        await accounts.set_role_notebook_login(ADMINISTRATOR.name, "ann")
    assert "Create a role of your own" in str(refused.value)


def test_delete_token_is_named_nowhere_in_the_package() -> None:
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = getattr(node, "name", None) or getattr(node, "attr", None)
            name = name or getattr(node, "id", None)
            if name == "delete_token":
                line = getattr(node, "lineno", 0)
                found.append(f"{path.relative_to(PACKAGE)}:{line}")
    assert found == []

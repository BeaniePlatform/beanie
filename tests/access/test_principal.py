"""One `Principal` for every rule function and right check, backed by `Effective`,
with `holds(principal, right, collection)` as the single check."""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR, TokenLimit
from beanie.platform.access import AccessRole, Collections, Principal, holds

pytestmark = pytest.mark.unit

EDITOR = AccessRole(
    name="editor",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    rights={
        Right.READ,
        Right.QUERY,
        Right.CREATE,
        Right.EDIT,
        Right.ASSISTANT,
    },
)
SHOP = AccessRole(
    name="shop",
    mode=Mode.FULL,
    collections=Collections.SELECTED,
    select=(Prefix("shop"),),
    exclude=(Name("shop_secret"),),
    rights={Right.READ, Right.EDIT},
)


def test_principal_of_builds_principal_from_roles_and_effective() -> None:
    found = Principal.of(name="ada", roles=[EDITOR], source="panel")
    assert found.name == "ada"
    assert found.roles == (EDITOR,)
    assert found.effective.top_mode() == Mode.NO_DELETE
    assert found.source == "panel"
    assert found.token is None
    assert found.administrator is False
    assert found.local is False
    assert holds(found, Right.EDIT, "orders") is True
    assert holds(found, Right.DELETE, "orders") is False


def test_token_limit_narrows_principal() -> None:
    limit = TokenLimit(
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=(Prefix("shop"),),
    )
    found = Principal.of(
        name="ada",
        roles=[EDITOR],
        limit=limit,
        source="mcp",
        token="laptop",
        token_id="tok-1",
    )
    assert found.source == "mcp"
    assert found.token == "laptop"
    assert found.effective.mode_on("shop_eu") == Mode.READ_ONLY
    assert holds(found, Right.READ, "shop_eu") is True
    assert holds(found, Right.EDIT, "shop_eu") is False
    assert holds(found, Right.READ, "other") is False


def test_administrator_principal_and_token_narrowing() -> None:
    boss = Principal.of(name="root", roles=[ADMINISTRATOR])
    assert boss.administrator is True
    assert boss.effective.top_mode() == Mode.FULL
    assert holds(boss, Right.MANAGE_USERS) is True

    narrow = Principal.of(
        name="root",
        roles=[ADMINISTRATOR],
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert narrow.administrator is False
    assert narrow.effective.mode_on("orders") == Mode.READ_ONLY
    assert holds(narrow, Right.READ, "orders") is True
    assert holds(narrow, Right.MANAGE_USERS) is False


def test_exclusions_on_role_block_collection() -> None:
    found = Principal.of(name="ada", roles=[SHOP])
    assert holds(found, Right.EDIT, "shop_eu") is True
    assert holds(found, Right.READ, "shop_secret") is False
    assert holds(found, Right.READ, "other") is False


def test_the_local_owner_is_local_and_may_do_everything() -> None:
    found = Principal.owner()
    assert found.local is True
    assert found.administrator is True
    assert found.effective.top_mode() == Mode.FULL
    assert holds(found, Right.MANAGE_USERS) is True


def test_the_assistant_is_the_same_person_with_another_source() -> None:
    panel = Principal.of(name="ada", roles=[EDITOR], source="panel")
    asked = panel.as_assistant()
    assert asked.source == "assistant"
    assert asked.model_copy(update={"source": "panel"}) == panel

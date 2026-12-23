"""Unit tests for administrator checks governing role management."""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import Group, Right, every_right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR, Role, TokenLimit
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

DATA = frozenset(r for r in Right if r.group is Group.DATA)
OTHERS = frozenset(r for r in every_right() if r.group is not Group.DATA)
DOCS_DIR = REPOSITORY / "docs" / "batteries"


def test_only_builtin_administrator_object_is_administrator() -> None:
    boss = Principal(name="root", roles=(ADMINISTRATOR,))
    assert boss.administrator is True

    # A custom role named "admin" or holding manage rights is NOT administrator
    fake = Role(
        name="admin",
        rights=frozenset(
            {Right.MANAGE_USERS, Right.MANAGE_ROLES, Right.MANAGE_TOKENS}
        ),
    )
    assert Principal(name="x", roles=(fake,)).administrator is False


def test_a_token_narrows_even_the_administrator() -> None:
    narrow = Principal(
        name="root",
        roles=(ADMINISTRATOR,),
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert narrow.administrator is False


def test_a_custom_access_role_is_never_administrator() -> None:
    custom = AccessRole(
        name="almost-all",
        mode=Mode.FULL,
        collections=Collections.ALL,
        exclude=(Name("audit"),),
        rights=DATA | (OTHERS - {Right.APPROVE_ACCOUNTS}),
        notebook_login="analysts",
    )
    assert Principal(name="x", roles=(custom,)).administrator is False


def test_local_owner_is_administrator() -> None:
    assert Principal.owner().administrator is True

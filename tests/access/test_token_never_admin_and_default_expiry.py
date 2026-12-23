"""Tokens are never administrators, hold data rights only, and default to 90-day expiry."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import DATA_RIGHTS, Right
from beanie.auth import ADMINISTRATOR, Authority, TokenLimit
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections, Principal, holds
from beanie.platform.access._accounts import Accounts, parse_expiry
from beanie.platform.access._principal import COOKIE, TOKEN
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

FIXED_NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.UTC)
FIXED_TODAY = FIXED_NOW.date()

VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)
MANAGER = AccessRole(
    name="manager",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    notebook_login="managers",
    rights=frozenset(
        {
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.MANAGE_USERS,
            Right.MANAGE_ROLES,
            Right.MANAGE_TOKENS,
            Right.NOTEBOOK,
            Right.ASSISTANT,
        }
    ),
)


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_tok_defaults") as db:
        found = Accounts(db, clock=lambda: FIXED_NOW)
        await found._start()
        await found.create_role(VIEWER)
        await found.create_role(MANAGER)
        await found.create_user("root", [ADMINISTRATOR.name])
        await found.create_user("mgr", [MANAGER.name])
        yield found


def test_principal_of_unscoped_admin_token_is_never_administrator() -> None:
    session_boss = Principal.of("root", [ADMINISTRATOR], entered=COOKIE)
    assert session_boss.administrator is True
    assert holds(session_boss, Right.MANAGE_USERS) is True
    assert holds(session_boss, Right.NOTEBOOK) is True
    assert session_boss.effective.problems(VIEWER) == []

    session_viewer = Principal.of("vi", [VIEWER], entered=COOKIE)
    assert session_viewer.effective.problems(MANAGER) != []

    token_boss = Principal.of(
        "root",
        [ADMINISTRATOR],
        limit=None,
        source="mcp",
        entered=TOKEN,
        token="laptop",
        token_id="tok-root-1",
    )
    assert token_boss.administrator is False
    for non_data in (
        Right.MANAGE_USERS,
        Right.MANAGE_ROLES,
        Right.MANAGE_TOKENS,
        Right.APPROVE_ACCOUNTS,
        Right.NOTEBOOK,
        Right.ASSISTANT,
        Authority.ADMINISTER,
    ):
        assert holds(token_boss, non_data) is False, (
            f"token must not hold {non_data!r}"
        )
    assert token_boss.effective.rights_somewhere() == frozenset(DATA_RIGHTS)
    assert token_boss.effective.problems(VIEWER) == [
        "a token cannot give a role"
    ]
    assert token_boss.effective.mode_on("orders") == Mode.FULL
    assert holds(token_boss, Right.READ, "orders") is True
    assert holds(token_boss, Right.DELETE, "orders") is True

    scoped_admin = Principal.of(
        "root",
        [ADMINISTRATOR],
        limit=TokenLimit(
            mode=Mode.READ_ONLY,
            rights={
                Right.READ,
                Right.MANAGE_USERS,
                Right.APPROVE_ACCOUNTS,
                Authority.ADMINISTER,
            },
        ),
        source="mcp",
        entered=TOKEN,
        token="scoped",
        token_id="tok-root-2",
    )
    assert scoped_admin.administrator is False
    assert holds(scoped_admin, Right.READ, "orders") is True
    assert holds(scoped_admin, Right.MANAGE_USERS) is False
    assert holds(scoped_admin, Right.APPROVE_ACCOUNTS) is False
    assert holds(scoped_admin, Authority.ADMINISTER) is False
    assert scoped_admin.effective.rights_somewhere() == frozenset({Right.READ})


def test_principal_of_unscoped_non_admin_token_strips_non_data_rights() -> (
    None
):
    token_mgr = Principal.of(
        "mgr",
        [MANAGER],
        limit=None,
        source="mcp",
        entered=TOKEN,
        token="ci",
        token_id="tok-mgr-1",
    )
    assert token_mgr.administrator is False
    assert holds(token_mgr, Right.READ, "orders") is True
    assert holds(token_mgr, Right.EDIT, "orders") is True
    assert holds(token_mgr, Right.DELETE, "orders") is False
    for non_data in (
        Right.MANAGE_USERS,
        Right.MANAGE_ROLES,
        Right.MANAGE_TOKENS,
        Right.NOTEBOOK,
        Right.ASSISTANT,
    ):
        assert holds(token_mgr, non_data) is False, (
            f"token must not hold {non_data!r}"
        )


async def test_accounts_find_token_for_unscoped_admin_token_is_not_admin(
    accounts: Accounts,
) -> None:
    secret, _ = await accounts.create_token("root", "laptop")
    principal = await accounts.find_token(secret)
    assert principal is not None
    assert principal.administrator is False
    assert principal.holds(Right.MANAGE_USERS) is False
    assert principal.holds(Right.MANAGE_ROLES) is False
    assert principal.holds(Right.MANAGE_TOKENS) is False
    assert principal.holds(Right.NOTEBOOK) is False
    assert principal.holds(Authority.ADMINISTER) is False
    assert principal.holds(Right.READ, "orders") is True


async def test_accounts_create_token_defaults_to_90_days_and_allows_overrides(
    accounts: Accounts,
) -> None:
    _, default_token = await accounts.create_token("root", "default-life")
    assert default_token.expires == FIXED_TODAY + dt.timedelta(days=90)

    _, never_token = await accounts.create_token(
        "root", "explicit-never", expires=None
    )
    assert never_token.expires is None

    explicit_day = FIXED_TODAY + dt.timedelta(days=30)
    _, custom_token = await accounts.create_token(
        "root", "explicit-30d", expires=explicit_day
    )
    assert custom_token.expires == explicit_day


def test_parse_expiry_supports_years_and_never_matching_panel_choices() -> (
    None
):
    assert parse_expiry("90d", FIXED_TODAY) == FIXED_TODAY + dt.timedelta(
        days=90
    )
    assert parse_expiry("1y", FIXED_TODAY) == FIXED_TODAY + dt.timedelta(
        days=365
    )
    assert parse_expiry("2Y", FIXED_TODAY) == FIXED_TODAY + dt.timedelta(
        days=730
    )
    assert parse_expiry("never", FIXED_TODAY) is None
    assert parse_expiry("  NEVER  ", FIXED_TODAY) is None

    with pytest.raises(AccessError) as raised:
        parse_expiry("3m", FIXED_TODAY)
    assert "'3m' is not an expiry" in str(raised.value)
    assert raised.value.beanie_hint
    assert "1y" in raised.value.beanie_hint
    assert "never" in raised.value.beanie_hint

    with pytest.raises(AccessError) as too_far:
        parse_expiry("101y", FIXED_TODAY)
    assert "36500" in str(too_far.value)
    assert too_far.value.beanie_hint

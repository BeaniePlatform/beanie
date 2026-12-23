"""Role collection selection modes (`Collections`: `all`, `non_sensitive`,
`selected`), exclusions that always win, and `Policy` integration."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import Role as AuthRole
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_role_coll") as db:
        found = Accounts(db)
        await found._start()
        yield found


def _policy_of(
    role: AccessRole, free: frozenset[str] = frozenset({"products", "notes"})
) -> Policy:
    return Policy(
        mode=Mode.FULL,
        person=effective([role], non_sensitive=free),
    )


def test_collections_enum_values_and_rejection() -> None:
    assert {mode.name: mode.value for mode in Collections} == {
        "ALL": "all",
        "NON_SENSITIVE": "non_sensitive",
        "SELECTED": "selected",
    }
    assert Collections.ALL == "all"
    assert Collections("non_sensitive") is Collections.NON_SENSITIVE
    with pytest.raises(ValueError):
        Collections("include")


def test_host_auth_role_has_no_collections_or_exclude_fields() -> None:
    assert "collections" not in AuthRole.model_fields
    assert "exclude" not in AuthRole.model_fields


async def test_stored_role_round_trips_collections_and_exclusions(
    accounts: Accounts,
) -> None:
    role = AccessRole(
        name="analysts",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        exclude=(Name("salary"), Prefix("audit_")),
        rights={Right.READ, Right.QUERY},
    )
    await accounts.create_role(role)
    got = await accounts.get_role("analysts")
    assert got == role
    assert got.collections is Collections.NON_SENSITIVE
    assert got.exclude == (Name("salary"), Prefix("audit_"))


def test_policy_reads_all_non_sensitive_and_selected_with_exclusions() -> None:
    ns_role = AccessRole(
        name="ns",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        exclude=(Name("notes"),),
        rights={Right.READ, Right.QUERY},
    )
    policy = _policy_of(ns_role)
    assert Right.READ in policy.rights_of("products")
    assert Right.READ not in policy.rights_of("notes")
    assert Right.READ not in policy.rights_of("customers")

    sel_role = AccessRole(
        name="sel",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("customers"), Prefix("order_")),
        exclude=(Name("order_secret"),),
        rights={Right.READ, Right.EDIT},
    )
    sel_policy = _policy_of(sel_role)
    assert Right.EDIT in sel_policy.rights_of("customers")
    assert Right.EDIT in sel_policy.rights_of("order_eu")
    assert Right.READ not in sel_policy.rights_of("order_secret")
    assert Right.READ not in sel_policy.rights_of("products")


def test_selected_requires_at_least_one_and_non_selected_refuses_select() -> (
    None
):
    with pytest.raises(AccessError, match="at least one"):
        AccessRole(name="empty", rights={Right.READ})
    for mode in (Collections.ALL, Collections.NON_SENSITIVE):
        with pytest.raises(AccessError, match="selected"):
            AccessRole(
                name="bad",
                collections=mode,
                select=(Name("orders"),),
                rights={Right.READ},
            )

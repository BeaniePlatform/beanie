"""Unit tests for the mandatory notebook_login invariant on AccessRole."""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR, Role
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._role import role_from_wire, role_to_wire
from tests.support.database import scratch_database

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("login", [None, ""])
def test_notebook_role_requires_non_empty_notebook_login(
    login: str | None,
) -> None:
    with pytest.raises(AccessError) as raised:
        AccessRole(
            name="analysts",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login=login,
        )
    assert (
        "notebook_login" in str(raised.value)
        or "login" in str(raised.value).lower()
    )
    assert raised.value.beanie_hint


@pytest.mark.parametrize(
    "login", ["Analysts", "1bad", "bad-name", "a b", "x" * 33]
)
def test_notebook_role_refuses_invalid_notebook_login_name(login: str) -> None:
    with pytest.raises(AccessError) as raised:
        AccessRole(
            name="analysts",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login=login,
        )
    assert "login" in str(raised.value).lower()
    assert raised.value.beanie_hint


def test_role_without_notebook_right_forbids_notebook_login_at_construction() -> (
    None
):
    with pytest.raises(AccessError) as raised:
        AccessRole(
            name="plain",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
            notebook_login="analysts",
        )
    assert "notebook" in str(raised.value).lower()
    assert raised.value.beanie_hint


@pytest.mark.parametrize("bad_login", [None, ""])
async def test_clearing_notebook_login_on_notebook_role_is_refused(
    bad_login: str | None,
) -> None:
    async with scratch_database("nb_login_clear") as db:
        accounts = Accounts(db)
        await accounts._start()
        role = AccessRole(
            name="analysts",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ, Right.NOTEBOOK},
            notebook_login="analysts",
        )
        await accounts.create_role(role)
        with pytest.raises(AccessError) as raised:
            await accounts.set_role_notebook_login("analysts", bad_login)
        assert "login" in str(raised.value).lower()
        assert raised.value.beanie_hint
        kept = await accounts.get_role("analysts")
        assert isinstance(kept, AccessRole)
        assert kept.notebook_login == "analysts"


def test_role_wire_round_trips_administrator_and_plain_role() -> None:
    assert role_from_wire(role_to_wire(ADMINISTRATOR)) is ADMINISTRATOR
    plain = Role(
        name="auditor",
        description="Audit reader",
        rights=frozenset({Right.READ}),
    )
    restored = role_from_wire(role_to_wire(plain))
    assert type(restored) is Role
    assert restored == plain

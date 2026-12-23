"""A role or a token that holds a write right without the view of its
collections is refused when it is made, with a hint that names View; the rights
of a person show a write only together with the view."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError, PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


def _role(name: str, *rights: Right) -> AccessRole:
    return AccessRole(
        name=name,
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=frozenset(rights),
    )


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_write_view") as db:
        found = Accounts(db)
        await found._start()
        await found.create_user("root", [ADMINISTRATOR.name])
        yield found


@pytest.mark.parametrize("right", [Right.CREATE, Right.EDIT, Right.DELETE])
async def test_a_role_with_a_write_and_no_view_is_refused(
    accounts: Accounts, right: Right
) -> None:
    with pytest.raises(AccessError) as caught:
        await accounts.create_role(_role("blind", right, Right.QUERY))
    assert "View" in str(caught.value)
    assert caught.value.beanie_hint
    assert "View" in caught.value.beanie_hint


async def test_a_role_with_the_view_and_a_write_is_kept(
    accounts: Accounts,
) -> None:
    await accounts.create_role(_role("ok", Right.READ, Right.EDIT))
    assert (await accounts.get_role("ok")).rights == {Right.READ, Right.EDIT}


async def test_a_token_with_a_write_and_no_view_is_refused(
    accounts: Accounts,
) -> None:
    await accounts.create_role(_role("ed", Right.READ, Right.EDIT))
    await accounts.create_user("ed", ["ed"])
    with pytest.raises(AccessError) as caught:
        await accounts.create_token(
            "ed", "blind", mode=Mode.FULL, rights={Right.EDIT}
        )
    assert "View" in str(caught.value)
    assert caught.value.beanie_hint
    assert "View" in caught.value.beanie_hint
    await accounts.create_token(
        "ed", "seeing", mode=Mode.FULL, rights={Right.READ, Right.EDIT}
    )


@pytest.mark.parametrize("right", [Right.CREATE, Right.EDIT, Right.DELETE])
def test_a_write_without_the_view_is_no_right_of_the_policy(
    right: Right,
) -> None:
    blind = Policy(mode=Mode.FULL, person=effective([_role("blind", right)]))
    assert blind.rights_of("orders") == frozenset()
    assert right not in blind.rights_anywhere()
    seeing = Policy(
        mode=Mode.FULL, person=effective([_role("sees", Right.READ, right)])
    )
    assert right in seeing.rights_of("orders")
    assert right in seeing.rights_anywhere()


async def test_the_refusal_names_only_the_writes_the_role_lists(
    accounts: Accounts,
) -> None:
    with pytest.raises(AccessError) as caught:
        await accounts.create_role(
            _role("blind", Right.CREATE, Right.EDIT, Right.QUERY)
        )
    assert str(caught.value).startswith(
        "the role 'blind' holds Add, Change without View"
    )


def test_a_write_the_person_does_not_hold_is_not_blamed_on_the_view() -> None:
    policy = Policy(
        mode=Mode.FULL, person=effective([_role("sees", Right.READ)])
    )
    with pytest.raises(PolicyError) as caught:
        policy.require("orders", Right.EDIT)
    assert "not among the rights you hold" in str(caught.value)
    blind = Policy(
        mode=Mode.FULL, person=effective([_role("blind", Right.EDIT)])
    )
    with pytest.raises(PolicyError) as seen:
        blind.require("orders", Right.EDIT)
    assert str(seen.value).startswith(
        "Change needs View on 'orders', which you do not hold"
    )

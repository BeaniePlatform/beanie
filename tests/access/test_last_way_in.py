"""Revoking a token never takes the last way in of the last administrator."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError, BeanieError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import LAST_WAY_IN, Accounts
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

PASSWORD = "a long password 1"
VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)
# the real clock: the database drops a token that ended in the real past
NOW = dt.datetime.now(dt.UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> dt.datetime:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
async def accounts(clock: _Clock) -> AsyncIterator[Accounts]:
    async with scratch_database("acc_way_in") as db:
        found = Accounts(db, clock=clock)
        await found._start()
        await found.create_role(VIEWER)
        yield found


async def _names(accounts: Accounts, user: str) -> list[str]:
    return sorted(t.name for t in await accounts.tokens(user))


async def test_the_only_token_of_the_last_administrator_stays(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token("bot", "ci")
    with pytest.raises(AccessError) as refused:
        await accounts.revoke_token("bot", "ci")
    assert isinstance(refused.value, BeanieError)
    assert refused.value.args[0] == LAST_WAY_IN
    assert refused.value.beanie_hint
    assert await _names(accounts, "bot") == ["ci"]
    assert await accounts.admin_count() == 1


async def test_one_of_two_tokens_of_the_last_administrator_goes(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token("bot", "ci")
    await accounts.create_token("bot", "spare")
    await accounts.revoke_token("bot", "ci")
    assert await _names(accounts, "bot") == ["spare"]
    with pytest.raises(AccessError, match=LAST_WAY_IN):
        await accounts.revoke_token("bot", "spare")


async def test_an_administrator_with_a_password_loses_the_token(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_token("ann", "ci")
    await accounts.revoke_token("ann", "ci")
    assert await _names(accounts, "ann") == []
    assert await accounts.admin_count() == 1


async def test_a_token_of_a_non_last_administrator_goes(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token("bot", "ci")
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.revoke_token("bot", "ci")
    assert await _names(accounts, "bot") == []
    assert await accounts.admin_count() == 1


async def test_an_expired_token_goes_when_it_was_no_way_in(
    accounts: Accounts, clock: _Clock
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token(
        "bot", "old", expires=(NOW + dt.timedelta(days=1)).date()
    )
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    clock.now = NOW + dt.timedelta(days=10)
    await accounts.revoke_token("bot", "old")
    assert await accounts.admin_count() == 1


async def test_the_token_of_someone_who_is_not_an_administrator_goes(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("eve", [VIEWER.name])
    await accounts.create_token("eve", "ci")
    await accounts.revoke_token("eve", "ci")
    assert await _names(accounts, "eve") == []


async def test_two_revokes_of_the_last_two_administrators_leave_one(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [ADMINISTRATOR.name])
    await accounts.create_user("bob", [ADMINISTRATOR.name])
    await accounts.create_token("ann", "ci")
    await accounts.create_token("bob", "ci")
    done = await asyncio.gather(
        accounts.revoke_token("ann", "ci"),
        accounts.revoke_token("bob", "ci"),
        return_exceptions=True,
    )
    refused = [d for d in done if isinstance(d, AccessError)]
    assert refused, done
    assert all(LAST_WAY_IN in str(d) for d in refused), done
    assert await accounts.admin_count() >= 1


async def test_two_revokes_of_the_last_two_tokens_of_one_person_keep_one(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_token("bot", "a")
    await accounts.create_token("bot", "b")
    done = await asyncio.gather(
        accounts.revoke_token("bot", "a"),
        accounts.revoke_token("bot", "b"),
        return_exceptions=True,
    )
    assert any(isinstance(d, AccessError) for d in done), done
    assert await accounts.admin_count() == 1
    assert len(await accounts.tokens("bot")) >= 1


async def test_a_token_goes_when_nobody_could_sign_in_anyway(
    accounts: Accounts,
) -> None:
    await accounts.create_user("bot", [ADMINISTRATOR.name])
    await accounts.create_user("eve", [VIEWER.name])
    await accounts.create_token("eve", "ci")
    assert await accounts.admin_count() == 0
    await accounts.revoke_token("eve", "ci")
    assert await _names(accounts, "eve") == []

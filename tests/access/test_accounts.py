"""Tests for accounts: users, roles, passwords, tokens, and expiry parsing.

A role is what a person may do and see at most. A token is one client of one
person and carries a `TokenLimit`. What is really allowed is the narrowest of
the role, the token, and the server. Nothing is written until something needs
to be stored, and only hashes of tokens and passwords are ever kept.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie._time import utcnow
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import (
    AccessError,
    AuthRefusedError,
    RoleNotFoundError,
    TokenNotFoundError,
    UserNotFoundError,
)
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import (
    SERVICE_COLLECTION,
    TOKEN_PREFIX,
    Accounts,
    parse_expiry,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

NOW = dt.datetime(2026, 11, 13, 12, 0, tzinfo=dt.UTC)

VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)
EDITOR = AccessRole(
    name="editor",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
)


class _MovableClock:
    def __init__(self) -> None:
        self.now: dt.datetime | None = None

    def __call__(self) -> dt.datetime:
        return self.now or utcnow()

    async def find_at(
        self, accounts: Accounts, secret: str, when: dt.datetime
    ) -> Any:
        self.now = when
        try:
            return await accounts.find_token(secret)
        finally:
            self.now = None


@pytest.fixture
def clock() -> _MovableClock:
    return _MovableClock()


@pytest.fixture
async def accounts_db(
    clock: _MovableClock,
) -> AsyncIterator[tuple[Accounts, AsyncDatabase[Any]]]:
    async with scratch_database("acc_core") as db:
        found = Accounts(db, clock=clock)
        await found._start()
        await found.create_role(VIEWER)
        await found.create_role(EDITOR)
        yield found, db


@pytest.fixture
def accounts(
    accounts_db: tuple[Accounts, AsyncDatabase[Any]],
) -> Accounts:
    return accounts_db[0]


async def _names(db: AsyncDatabase[Any]) -> list[str]:
    return await db.list_collection_names()


async def _made_here(
    db: AsyncDatabase[Any], prefix: str = SERVICE_COLLECTION
) -> list[str]:
    return [n for n in await _names(db) if n.startswith(prefix)]


# -------------------------------------------------------- nothing until needed


async def test_reading_creates_nothing() -> None:
    async with scratch_database("acc_lazy") as db:
        accounts = Accounts(db)
        await accounts._start(indexes=False)
        assert await accounts.users() == []
        assert await accounts.find_token("bmcp_nothing") is None
        assert [r.name for r in await accounts.roles()] == [ADMINISTRATOR.name]
        assert await _made_here(db) == []


async def test_the_first_write_creates_the_collections_with_indexes(
    accounts_db: tuple[Accounts, AsyncDatabase[Any]],
) -> None:
    accounts, db = accounts_db
    await accounts.create_user("ann", [VIEWER.name])
    assert f"{SERVICE_COLLECTION}_users" in await _names(db)
    indexes = await db[f"{SERVICE_COLLECTION}_identifiers"].index_information()
    assert any("value" in str(spec["key"]) for spec in indexes.values())


async def test_the_collection_name_can_be_chosen() -> None:
    async with scratch_database("acc_custom") as db:
        accounts = Accounts(db, collection="my_service")
        await accounts._start()
        await accounts.create_user("ann", [ADMINISTRATOR.name])
        assert "my_service_users" in await _names(db)
        assert await _made_here(db) == []
        again = Accounts(db)
        await again._start()
        assert await again.users() == []
        await again.create_user("bob", [ADMINISTRATOR.name])
        assert [u.name for u in await accounts.users()] == ["ann"]


async def test_the_people_are_apart_from_the_application_users(
    accounts_db: tuple[Accounts, AsyncDatabase[Any]],
) -> None:
    accounts, db = accounts_db
    await accounts.create_user("ann", [VIEWER.name])
    assert "auth_users" not in await _names(db)


# ------------------------------------------------------------------- roles


async def test_built_in_administrator_exists_and_cannot_be_removed(
    accounts: Accounts,
) -> None:
    roles = {r.name: r for r in await accounts.roles()}
    assert roles[ADMINISTRATOR.name] == ADMINISTRATOR
    with pytest.raises(AccessError, match="built-in"):
        await accounts.delete_role(ADMINISTRATOR.name)


async def test_a_custom_role_carries_mode_and_visibility(
    accounts: Accounts,
) -> None:
    support = AccessRole(
        name="support",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ},
    )
    await accounts.create_role(support)
    role = await accounts.get_role("support")
    assert role == support
    assert role.mode is Mode.READ_ONLY
    assert role.select == (Name("orders"),)
    assert role.exclude == ()


async def test_a_role_cannot_replace_a_built_in_one(
    accounts: Accounts,
) -> None:
    with pytest.raises(AccessError, match="built-in"):
        await accounts.create_role(
            AccessRole(
                name=ADMINISTRATOR.name,
                mode=Mode.FULL,
                collections=Collections.ALL,
                rights={Right.READ},
            )
        )


async def test_a_role_in_use_cannot_be_removed(accounts: Accounts) -> None:
    support = AccessRole(
        name="support",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    await accounts.create_role(support)
    await accounts.create_user("ann", [support.name])
    with pytest.raises(AccessError, match="used by"):
        await accounts.delete_role("support")
    await accounts.delete_user("ann")
    await accounts.delete_role("support")
    with pytest.raises(RoleNotFoundError, match="no role"):
        await accounts.get_role("support")


async def test_bad_role_names_are_refused(accounts: Accounts) -> None:
    with pytest.raises(AccessError, match="name"):
        await accounts.create_role(
            AccessRole(
                name="a b",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights={Right.READ},
            )
        )


# ------------------------------------------------------------------- users


async def test_users_have_a_role_and_no_password_by_default(
    accounts: Accounts,
) -> None:
    user = await accounts.create_user("ann", [EDITOR.name])
    assert user.name == "ann"
    assert user.roles == ("editor",)
    assert user.password_hash is None
    assert [u.name for u in await accounts.users()] == ["ann"]


async def test_a_user_needs_a_known_role(accounts: Accounts) -> None:
    ghost = AccessRole(
        name="ghost",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    with pytest.raises(RoleNotFoundError, match="no role"):
        await accounts.create_user("ann", [ghost.name])


async def test_a_user_name_is_taken_once(accounts: Accounts) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    with pytest.raises(AccessError, match="already"):
        await accounts.create_user("ann", [EDITOR.name])


async def test_a_users_role_can_change(accounts: Accounts) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    await accounts.set_roles("ann", [EDITOR.name])
    assert (await accounts.get_user("ann")).roles == ("editor",)


async def test_unknown_users_are_an_error(accounts: Accounts) -> None:
    with pytest.raises(UserNotFoundError, match="no user"):
        await accounts.get_user("ghost")
    with pytest.raises(UserNotFoundError, match="no user"):
        await accounts.delete_user("ghost")


# --------------------------------------------------------------- passwords


async def test_short_passwords_are_refused(accounts: Accounts) -> None:
    with pytest.raises(AccessError, match="at least"):
        await accounts.create_user("ann", [VIEWER.name], password="short")
    with pytest.raises(UserNotFoundError, match="no user"):
        await accounts.get_user("ann")


async def test_a_password_is_checked_against_the_stored_hash(
    accounts: Accounts,
) -> None:
    await accounts.create_user(
        "ann", [VIEWER.name], password="a long enough pass"
    )
    stored = (await accounts.get_user("ann")).password_hash
    assert stored is not None
    assert "long enough" not in stored
    assert await accounts.check_password("ann", "a long enough pass")
    assert not await accounts.check_password("ann", "nope nope nope")
    assert not await accounts.check_password("ghost", "a long enough pass")


async def test_a_user_without_a_password_cannot_log_in(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    assert not await accounts.check_password("ann", "")
    assert not await accounts.check_password("ann", "anything at all")


async def test_a_password_can_be_changed(accounts: Accounts) -> None:
    await accounts.create_user(
        "ann", [VIEWER.name], password="first password!"
    )
    await accounts.set_password("ann", "second password!")
    assert not await accounts.check_password("ann", "first password!")
    assert await accounts.check_password("ann", "second password!")


# ------------------------------------------------------------------ tokens


async def test_a_token_is_random_prefixed_and_defaults_to_the_person(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [EDITOR.name])
    secret, token = await accounts.create_token("ann", "laptop")
    assert secret.startswith(TOKEN_PREFIX)
    assert len(secret) >= 40
    assert token.limit is None
    core = await accounts.auth.principal_for_token(secret, kinds=("api",))
    assert core is not None
    assert accounts.auth.can(core, Right.EDIT)
    assert not accounts.auth.can(core, Right.DELETE)
    other, _ = await accounts.create_token("ann", "script")
    assert other != secret


async def test_only_the_hash_of_a_token_is_kept(
    accounts_db: tuple[Accounts, AsyncDatabase[Any]],
) -> None:
    accounts, db = accounts_db
    await accounts.create_user("ann", [EDITOR.name])
    secret, _ = await accounts.create_token("ann", "laptop")
    stored = [
        d for name in await _made_here(db) async for d in db[name].find()
    ]
    assert secret not in str(stored)


async def test_a_token_finds_its_principal(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [EDITOR.name])
    secret, _ = await accounts.create_token(
        "ann",
        "laptop",
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.EDIT},
    )
    principal = await clock.find_at(accounts, secret, NOW)
    assert principal.name == "ann"
    assert [r.name for r in principal.roles] == ["editor"]
    assert principal.token == "laptop"
    assert principal.effective.mode_on("orders") is Mode.NO_DELETE


async def test_a_token_cannot_exceed_the_role(accounts: Accounts) -> None:
    await accounts.create_user("bob", [VIEWER.name])
    with pytest.raises(AccessError):
        await accounts.create_token(
            "bob",
            "x",
            mode=Mode.FULL,
            rights={Right.READ},
        )


async def test_a_token_is_not_made_for_an_inactive_person(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [EDITOR.name])
    person = await accounts.auth.user_model.find_one()
    assert person is not None
    await person.set({"is_active": False})
    with pytest.raises(AuthRefusedError, match="not active"):
        await accounts.create_token("ann", "laptop")
    assert await accounts.tokens("ann") == []


async def test_lowering_a_role_lowers_its_tokens_at_once(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [EDITOR.name])
    secret, _ = await accounts.create_token(
        "ann",
        "script",
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.EDIT},
    )
    await accounts.set_roles("ann", [VIEWER.name])
    principal = await clock.find_at(accounts, secret, NOW)
    assert principal.effective.mode_on("orders") is Mode.READ_ONLY


async def test_an_expired_token_finds_nobody(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    secret, _ = await accounts.create_token(
        "ann", "old", expires=dt.date(2090, 1, 1)
    )
    live, _ = await accounts.create_token(
        "ann", "new", expires=dt.date(2090, 1, 3)
    )
    between = dt.datetime(2090, 1, 2, 12, 0, tzinfo=dt.UTC)
    assert await clock.find_at(accounts, secret, between) is None
    assert await clock.find_at(accounts, live, between) is not None


async def test_unknown_and_empty_tokens_find_nobody(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    assert await clock.find_at(accounts, "", NOW) is None
    assert await clock.find_at(accounts, "bmcp_nope", NOW) is None


async def test_a_revoked_token_stops_working_at_once(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    secret, _ = await accounts.create_token("ann", "laptop")
    await accounts.revoke_token("ann", "laptop")
    assert await clock.find_at(accounts, secret, NOW) is None
    with pytest.raises(TokenNotFoundError, match="no token"):
        await accounts.revoke_token("ann", "laptop")


async def test_removing_a_user_removes_their_tokens(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    secret, _ = await accounts.create_token("ann", "laptop")
    await accounts.delete_user("ann")
    assert await clock.find_at(accounts, secret, NOW) is None
    assert await accounts.tokens("ann") == []


async def test_token_names_are_unique_per_user(accounts: Accounts) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    await accounts.create_user("bob", [VIEWER.name])
    await accounts.create_token("ann", "laptop")
    await accounts.create_token("bob", "laptop")
    with pytest.raises(AccessError, match="already"):
        await accounts.create_token("ann", "laptop")


async def test_tokens_are_listed_without_their_secrets(
    accounts: Accounts,
) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    await accounts.create_token("ann", "laptop", expires=dt.date(2030, 1, 1))
    [token] = await accounts.tokens("ann")
    assert token.name == "laptop"
    assert token.expires == dt.date(2030, 1, 1)
    assert not hasattr(token, "secret")


async def test_last_use_is_noted_at_most_once_a_minute(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [VIEWER.name])
    secret, _ = await accounts.create_token("ann", "laptop")
    await clock.find_at(accounts, secret, NOW)
    [first] = await accounts.tokens("ann")
    assert first.last_used is not None
    soon = NOW + dt.timedelta(seconds=20)
    await clock.find_at(accounts, secret, soon)
    [second] = await accounts.tokens("ann")
    assert second.last_used == first.last_used
    later = NOW + dt.timedelta(hours=2)
    await clock.find_at(accounts, secret, later)
    [third] = await accounts.tokens("ann")
    assert third.last_used is not None
    assert third.last_used > first.last_used


async def test_the_principal_key_changes_when_the_policy_does(
    accounts: Accounts, clock: _MovableClock
) -> None:
    await accounts.create_user("ann", [EDITOR.name])
    secret, _ = await accounts.create_token(
        "ann",
        "script",
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.EDIT},
    )
    before = (await clock.find_at(accounts, secret, NOW)).key
    await accounts.set_roles("ann", [VIEWER.name])
    after = (await clock.find_at(accounts, secret, NOW)).key
    assert before != after
    again = (await clock.find_at(accounts, secret, NOW)).key
    assert after == again


def test_expiry_can_be_days_weeks_or_a_date() -> None:
    today = dt.date(2026, 11, 13)
    assert parse_expiry("90d", today) == dt.date(2027, 2, 11)
    assert parse_expiry("2w", today) == dt.date(2026, 11, 27)
    assert parse_expiry("2027-01-31", today) == dt.date(2027, 1, 31)
    assert parse_expiry(" 1D ", today) == dt.date(2026, 11, 14)


@pytest.mark.parametrize(
    "text, message, hint",
    [
        ("", "is not an expiry", "90d"),
        ("soon", "is not an expiry", "90d"),
        ("-3d", "is not an expiry", "90d"),
        ("2027-13-01", "is not an expiry", "90d"),
    ],
)
def test_bad_expiries_are_refused(text: str, message: str, hint: str) -> None:
    with pytest.raises(AccessError, match=message) as refused:
        parse_expiry(text, dt.date(2026, 11, 13))
    assert refused.value.beanie_hint is not None
    assert hint in refused.value.beanie_hint

"""Isolation in `Accounts`: principal cache keys reflect role rights,
`models_for` isolates classes per database, and old database entries are
evicted so long-running processes stay bounded.
"""

from __future__ import annotations

import gc
import weakref
from collections.abc import Iterable
from typing import Any

import pytest
from pymongo import AsyncMongoClient

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.access._accounts import Accounts, models_for
from tests.support.database import scratch_database, unique_database_name

pytestmark = pytest.mark.feature


def _principal(rows: Iterable[str] = ()) -> Principal:
    names = tuple(Name(name) for name in rows)
    role = (
        AccessRole(
            name="viewer",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=names,
            rights={Right.READ},
        )
        if names
        else AccessRole(
            name="viewer",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
        )
    )
    return Principal.of(name="ann", roles=[role], token_id="tok-1")


def test_the_key_changes_when_the_rights_of_the_role_change() -> None:
    assert _principal(["orders"]).key != _principal([]).key
    assert _principal(["a"]).key != _principal(["b"]).key
    assert _principal(["a"]).key != _principal(["a", "b"]).key


def test_the_same_person_has_the_same_key() -> None:
    assert _principal(["a"]).key == _principal(["a"]).key


def test_the_classes_of_one_database_are_shared_and_of_two_are_not(
    cli: AsyncMongoClient[Any],
) -> None:
    db_one = cli[unique_database_name("acc_iso_a")]
    db_two = cli[unique_database_name("acc_iso_b")]
    first = models_for("_people", db_one)
    assert models_for("_people", db_one) is first
    assert models_for("_people", db_two) is not first
    assert models_for("_people", db_two).user is not first.user


async def test_two_accounts_on_two_databases_keep_their_own_people() -> None:
    async with (
        scratch_database("acc_iso_one") as db_one,
        scratch_database("acc_iso_two") as db_two,
    ):
        first = Accounts(db_one)
        second = Accounts(db_two)
        await first._start()
        await second._start()
        await first.create_user("ann", [ADMINISTRATOR.name])
        await second.create_user("bob", [ADMINISTRATOR.name])
        assert [u.name for u in await first.users()] == ["ann"]
        assert [u.name for u in await second.users()] == ["bob"]
        await first.create_user("cy", [ADMINISTRATOR.name])
        assert [u.name for u in await second.users()] == ["bob"]


def test_the_databases_of_the_classes_do_not_stay_forever(
    cli: AsyncMongoClient[Any],
) -> None:
    first = cli[unique_database_name("acc_evict_0")]
    seen = weakref.ref(first)
    models_for("_people", first)
    del first
    for number in range(40):
        models_for("_people", cli[unique_database_name(f"acc_evict_{number}")])
    gc.collect()
    assert seen() is None


def test_a_database_that_is_asked_again_keeps_its_classes(
    cli: AsyncMongoClient[Any],
) -> None:
    database = cli[unique_database_name("acc_keep_0")]
    first = models_for("_people", database)
    for number in range(5):
        models_for("_people", cli[unique_database_name(f"acc_keep_{number}")])
    assert models_for("_people", database) is first

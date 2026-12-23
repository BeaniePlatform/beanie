"""Corrupt stored role rows must be isolated: unrelated tokens, sessions, and
role listing/deletion/replacement (Python API and CLI) keep working, while
holders of a corrupt role fail closed. Real database, no mocks.
"""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from pymongo import MongoClient

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.executors._accounts import role_group
from beanie.executors._common import Connection
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature

PASSWORD = "a-long-password-for-role-resilience"

SUPPORT = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"), Prefix("Order")),
    rights={Right.READ, Right.CREATE, Right.EDIT},
)
LATER = AccessRole(
    name="later",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("Invoice"),),
    rights={Right.READ},
)

CORRUPT_VARIANTS: list[Any] = [
    pytest.param(
        {"mode": "append-only"},
        AccessError,
        ("later", "append-only", "mode"),
        "read-only",
        id="unknown-mode",
    ),
    pytest.param(
        {"collections": "tagged"},
        AccessError,
        ("later", "tagged", "collections"),
        "selected",
        id="unknown-collections",
    ),
    pytest.param(
        {"collections": "selected", "select": []},
        AccessError,
        ("at least one",),
        "select=[",
        id="selected-empty",
    ),
    pytest.param(
        {"collections": "selected", "select": [{"glob": "x*"}]},
        ValidationError,
        ("glob", "Extra inputs"),
        None,
        id="broken-matcher",
    ),
]


def _assert_corrupt_error(
    caught: Exception,
    expected_msg_parts: tuple[str, ...],
    expected_hint_part: str | None,
) -> None:
    text = str(caught)
    for part in expected_msg_parts:
        assert part.lower() in text.lower(), (part, text)
    if isinstance(caught, AccessError):
        assert expected_hint_part is not None
        hint = caught.beanie_hint or ""
        assert expected_hint_part.lower() in hint.lower(), (
            expected_hint_part,
            hint,
        )


async def _corrupt_stored_role(
    accounts: Accounts, name: str, patch: dict[str, Any]
) -> None:
    collection = accounts._models.role.get_pymongo_collection(
        accounts.database
    )
    result = await collection.update_one({"name": name}, {"$set": patch})
    assert result.matched_count == 1
    # Force next lookup/token refresh to re-read from MongoDB
    accounts.auth._roles_loaded_at = None


@pytest.mark.parametrize(
    "corrupt_patch,expected_exc,msg_parts,hint_part",
    CORRUPT_VARIANTS,
)
async def test_corrupt_role_isolates_unrelated_readers_and_fails_closed_for_holders(
    corrupt_patch: dict[str, Any],
    expected_exc: type[Exception],
    msg_parts: tuple[str, ...],
    hint_part: str | None,
) -> None:
    async with scratch_database() as db:
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_role(SUPPORT)
        await accounts.create_role(LATER)

        await accounts.create_user("ann", [SUPPORT.name], password=PASSWORD)
        bob = await accounts.create_user(
            "bob", [LATER.name], password=PASSWORD
        )
        carol = await accounts.create_user(
            "carol", [SUPPORT.name, LATER.name], password=PASSWORD
        )

        ann_token, _ = await accounts.create_token("ann", "ann-api")
        bob_token, _ = await accounts.create_token("bob", "bob-api")
        carol_token, _ = await accounts.create_token("carol", "carol-api")

        ann_session = await accounts.sign_in("ann", PASSWORD)
        bob_session = await accounts.sign_in("bob", PASSWORD)
        carol_session = await accounts.sign_in("carol", PASSWORD)
        assert ann_session is not None
        assert bob_session is not None
        assert carol_session is not None

        await _corrupt_stored_role(accounts, LATER.name, corrupt_patch)

        # Listing roles omits the corrupt row and keeps every valid role
        listed = await accounts.roles()
        assert [r.name for r in listed] == [ADMINISTRATOR.name, SUPPORT.name]
        by_name = await accounts.roles_by_name()
        assert set(by_name) == {ADMINISTRATOR.name, SUPPORT.name}

        # Unrelated holder's token and session keep working normally
        ann_principal = await accounts.find_token(ann_token)
        assert ann_principal is not None
        assert ann_principal.name == "ann"
        assert ann_principal.holds(Right.READ, "Customer")

        ann_sess = await accounts.find_session(ann_session)
        assert ann_sess is not None
        assert ann_sess.user.name == "ann"

        # Holders of the corrupt role fail closed (no rights granted, no crash)
        assert await accounts.find_token(bob_token) is None
        assert await accounts.find_session(bob_session) is None
        # Even when combined with a valid role, a corrupt role fails closed
        assert await accounts.find_token(carol_token) is None
        assert await accounts.find_session(carol_session) is None

        # Direct lookup of the corrupt role or its holders' roles raises loudly
        # with actionable message and hint
        with pytest.raises(expected_exc) as caught_role:
            await accounts.get_role(LATER.name)
        _assert_corrupt_error(caught_role.value, msg_parts, hint_part)

        with pytest.raises(expected_exc) as caught_bob:
            await accounts.roles_of(bob.id)
        _assert_corrupt_error(caught_bob.value, msg_parts, hint_part)

        with pytest.raises(expected_exc) as caught_carol:
            await accounts.roles_of(carol.id)
        _assert_corrupt_error(caught_carol.value, msg_parts, hint_part)


@pytest.mark.parametrize(
    "corrupt_patch,_expected_exc,_msg_parts,_hint_part",
    CORRUPT_VARIANTS,
)
async def test_corrupt_role_can_be_deleted_when_unused_and_repaired_for_holders(
    corrupt_patch: dict[str, Any],
    _expected_exc: type[Exception],
    _msg_parts: tuple[str, ...],
    _hint_part: str | None,
) -> None:
    async with scratch_database() as db:
        accounts = Accounts(db)
        await accounts._start(indexes=True)
        await accounts.create_role(SUPPORT)
        await accounts.create_role(LATER)
        await accounts.create_user("bob", [LATER.name], password=PASSWORD)
        bob_token, _ = await accounts.create_token("bob", "bob-api")
        bob_session = await accounts.sign_in("bob", PASSWORD)
        assert bob_session is not None

        await _corrupt_stored_role(accounts, LATER.name, corrupt_patch)

        # Still refuses deletion while a user references the corrupt role
        with pytest.raises(AccessError, match="used by") as in_use:
            await accounts.delete_role(LATER.name)
        assert "another role" in (in_use.value.beanie_hint or "").lower()

        repaired = AccessRole(
            name=LATER.name,
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights={Right.READ},
        )

        # replace=False on a corrupt row still refuses with AccessError + hint
        with pytest.raises(AccessError, match="already exists") as exists_err:
            await accounts.create_role(repaired, replace=False)
        assert "replace=true" in (exists_err.value.beanie_hint or "").lower()

        # replace=True repairs the role in place and refreshes Auth's role cache
        # so existing holders' tokens, sessions, and roles() immediately recover
        await accounts.create_role(repaired, replace=True)
        assert await accounts.get_role(LATER.name) == repaired
        assert [r.name for r in await accounts.roles()] == [
            ADMINISTRATOR.name,
            LATER.name,
            SUPPORT.name,
        ]
        bob_principal = await accounts.find_token(bob_token)
        assert bob_principal is not None
        assert bob_principal.name == "bob"
        assert bob_principal.holds(Right.READ, "Invoice")
        bob_sess = await accounts.find_session(bob_session)
        assert bob_sess is not None
        assert bob_sess.user.name == "bob"

        # Corrupt again, reassign bob away, and verify delete_role removes it
        await _corrupt_stored_role(accounts, LATER.name, corrupt_patch)
        await accounts.set_roles("bob", [SUPPORT.name])
        await accounts.delete_role(LATER.name)
        assert (
            await accounts._models.role.find_one({"name": LATER.name}) is None
        )


@pytest.mark.parametrize(
    "corrupt_patch",
    [
        pytest.param({"mode": "append-only"}, id="unknown-mode"),
        pytest.param({"collections": "tagged"}, id="unknown-collections"),
        pytest.param(
            {"collections": "selected", "select": []}, id="selected-empty"
        ),
        pytest.param(
            {"collections": "selected", "select": [{"glob": "x*"}]},
            id="broken-matcher",
        ),
    ],
)
def test_role_cli_list_replace_and_delete_work_with_corrupt_role(
    corrupt_patch: dict[str, Any],
) -> None:
    db_name = unique_database_name("corrupt_role_cli")
    dsn = server_dsn()
    conn = Connection(dsn, None, None, db_name, 5000, "_beanie_admin")
    runner = CliRunner()
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        r_sup = runner.invoke(
            role_group,
            ["create", "support", "--preset", "read-only-strict"],
            obj=conn,
        )
        assert r_sup.exit_code == 0, r_sup.output
        r_lat = runner.invoke(
            role_group,
            ["create", "later", "--preset", "read-only-strict"],
            obj=conn,
        )
        assert r_lat.exit_code == 0, r_lat.output

        roles_coll = client[db_name][f"{conn.collection}_roles"]
        updated = roles_coll.update_one(
            {"name": "later"}, {"$set": corrupt_patch}
        )
        assert updated.matched_count == 1

        # CLI role list succeeds and lists valid roles without crashing
        listed = runner.invoke(role_group, ["list"], obj=conn)
        assert listed.exit_code == 0, listed.output
        assert "support" in listed.output

        # CLI role create --replace repairs the corrupt row
        replaced = runner.invoke(
            role_group,
            ["create", "later", "--preset", "read-only-strict", "--replace"],
            obj=conn,
        )
        assert replaced.exit_code == 0, replaced.output
        listed_after_replace = runner.invoke(role_group, ["list"], obj=conn)
        assert listed_after_replace.exit_code == 0, listed_after_replace.output
        assert "later" in listed_after_replace.output

        # Corrupt again and verify CLI role delete removes the corrupt row
        updated2 = roles_coll.update_one(
            {"name": "later"}, {"$set": corrupt_patch}
        )
        assert updated2.matched_count == 1
        deleted = runner.invoke(role_group, ["delete", "later"], obj=conn)
        assert deleted.exit_code == 0, deleted.output
        assert roles_coll.find_one({"name": "later"}) is None
    finally:
        client.drop_database(db_name)
        client.close()

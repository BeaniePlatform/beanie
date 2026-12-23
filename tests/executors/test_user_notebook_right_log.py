"""Feature tests for direct-notebook security logging on CLI user commands."""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

SERVICE_COLLECTION = "_beanie_admin"
NOTEBOOK_DIRECT_RIGHT = "$tools:notebook-direct"


def _invoke(
    product: str,
    sync_database: Database[Any],
    *args: str,
    stdin: str | None = None,
) -> Any:
    return CliRunner().invoke(
        cli,
        [
            product,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            *args,
        ],
        input=stdin,
    )


def _user_line(
    product: str, sync_database: Database[Any], name: str
) -> str | None:
    listed = _invoke(product, sync_database, "user", "list")
    assert listed.exit_code == 0, listed.output
    return next(
        (
            line
            for line in listed.output.splitlines()
            if line.split()[:1] == [name]
        ),
        None,
    )


def _security_entries(
    sync_database: Database[Any], action: str
) -> list[dict[str, Any]]:
    return list(
        sync_database[journal_collection(SERVICE_COLLECTION)].find(
            {"security": True, "action": action}
        )
    )


def _refuse_log_action(sync_database: Database[Any], action: str) -> None:
    validator: dict[str, Any] = {"action": {"$ne": action}}
    if (
        journal_collection(SERVICE_COLLECTION)
        in sync_database.list_collection_names()
    ):
        sync_database.command(
            "collMod",
            journal_collection(SERVICE_COLLECTION),
            validator=validator,
        )
    else:
        sync_database.create_collection(
            journal_collection(SERVICE_COLLECTION), validator=validator
        )


def _assert_right_entry(
    entry: dict[str, Any], action: str, target: str
) -> None:
    assert entry["action"] == action
    assert entry["status"] == "done"
    assert entry["user"] is None
    assert entry["detail"] == {
        "right": NOTEBOOK_DIRECT_RIGHT,
        "kind": "user",
        "target": target,
        "by": "command line",
    }


def _assert_account_entry(
    entry: dict[str, Any], action: str, target: str
) -> None:
    assert entry["action"] == action
    assert entry["status"] == "done"
    assert entry["user"] is None
    assert entry["detail"]["target"] == target
    assert entry["detail"]["by"] == "command line"


def _create_roles(product: str, sync_database: Database[Any]) -> None:
    for name in ("reader", "viewer"):
        made = _invoke(
            product,
            sync_database,
            "role",
            "create",
            name,
            "--mode",
            "read-only",
        )
        assert made.exit_code == 0, made.output
    direct = _invoke(
        product,
        sync_database,
        "role",
        "create",
        "direct",
        "--mode",
        "full",
        "--right",
        NOTEBOOK_DIRECT_RIGHT,
        "--notebook-login",
        "analysts",
    )
    assert direct.exit_code == 0, direct.output


def _create_user(
    product: str, sync_database: Database[Any], name: str, *roles: str
) -> None:
    args = ["user", "create", name]
    for role in roles:
        args.extend(["--role", role])
    made = _invoke(product, sync_database, *args)
    assert made.exit_code == 0, made.output


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "roles",
    [
        ("admin",),
        ("direct",),
        ("admin", "direct"),
        ("reader", "direct"),
    ],
)
def test_user_create_with_notebook_roles_logs_one_grant_and_user_add(
    sync_database: Database[Any], product: str, roles: tuple[str, ...]
) -> None:
    _create_roles(product, sync_database)
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    args = ["user", "create", "boss"]
    for role in roles:
        args.extend(["--role", role])
    made = _invoke(product, sync_database, *args)
    assert made.exit_code == 0, made.output

    [grant] = _security_entries(sync_database, "grant")
    _assert_right_entry(grant, "grant", "boss")
    assert _security_entries(sync_database, "revoke") == []
    [added] = _security_entries(sync_database, "user_add")
    _assert_account_entry(added, "user_add", "boss")


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_user_create_without_notebook_role_logs_no_grant(
    sync_database: Database[Any], product: str
) -> None:
    _create_roles(product, sync_database)
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    made = _invoke(
        product, sync_database, "user", "create", "ed", "--role", "reader"
    )
    assert made.exit_code == 0, made.output

    assert _security_entries(sync_database, "grant") == []
    assert _security_entries(sync_database, "revoke") == []
    [added] = _security_entries(sync_database, "user_add")
    _assert_account_entry(added, "user_add", "ed")


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "before_roles",
    [("admin",), ("direct",), ("admin", "direct")],
)
def test_user_role_demotion_logs_one_revoke_and_user_roles(
    sync_database: Database[Any], product: str, before_roles: tuple[str, ...]
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "root", "admin")
    _create_user(product, sync_database, "boss", *before_roles)
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    demoted = _invoke(product, sync_database, "user", "role", "boss", "reader")
    assert demoted.exit_code == 0, demoted.output

    [revoke] = _security_entries(sync_database, "revoke")
    _assert_right_entry(revoke, "revoke", "boss")
    assert _security_entries(sync_database, "grant") == []
    [changed] = _security_entries(sync_database, "user_roles")
    _assert_account_entry(changed, "user_roles", "boss")


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "after_roles",
    [("admin",), ("direct",), ("admin", "direct")],
)
def test_user_role_promotion_logs_one_grant_and_user_roles(
    sync_database: Database[Any], product: str, after_roles: tuple[str, ...]
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "ed", "reader")
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    promoted = _invoke(
        product, sync_database, "user", "role", "ed", *after_roles
    )
    assert promoted.exit_code == 0, promoted.output

    [grant] = _security_entries(sync_database, "grant")
    _assert_right_entry(grant, "grant", "ed")
    assert _security_entries(sync_database, "revoke") == []
    [changed] = _security_entries(sync_database, "user_roles")
    _assert_account_entry(changed, "user_roles", "ed")


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "before_roles,after_roles",
    [
        (("admin",), ("direct",)),
        (("direct",), ("admin",)),
        (("admin", "direct"), ("direct", "reader")),
        (("reader",), ("viewer",)),
    ],
)
def test_user_role_unchanged_notebook_right_logs_no_grant_or_revoke(
    sync_database: Database[Any],
    product: str,
    before_roles: tuple[str, ...],
    after_roles: tuple[str, ...],
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "root", "admin")
    _create_user(product, sync_database, "boss", *before_roles)
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    switched = _invoke(
        product, sync_database, "user", "role", "boss", *after_roles
    )
    assert switched.exit_code == 0, switched.output

    assert _security_entries(sync_database, "grant") == []
    assert _security_entries(sync_database, "revoke") == []
    [changed] = _security_entries(sync_database, "user_roles")
    _assert_account_entry(changed, "user_roles", "boss")


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "held_roles",
    [("admin",), ("direct",), ("admin", "direct")],
)
def test_user_delete_of_notebook_holder_logs_one_revoke_and_user_delete(
    sync_database: Database[Any], product: str, held_roles: tuple[str, ...]
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "root", "admin")
    _create_user(product, sync_database, "boss", *held_roles)
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    deleted = _invoke(product, sync_database, "user", "delete", "boss")
    assert deleted.exit_code == 0, deleted.output

    [revoke] = _security_entries(sync_database, "revoke")
    _assert_right_entry(revoke, "revoke", "boss")
    assert _security_entries(sync_database, "grant") == []
    [removed] = _security_entries(sync_database, "user_delete")
    _assert_account_entry(removed, "user_delete", "boss")


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_user_delete_without_notebook_right_logs_no_revoke(
    sync_database: Database[Any], product: str
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "ed", "reader")
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    deleted = _invoke(product, sync_database, "user", "delete", "ed")
    assert deleted.exit_code == 0, deleted.output

    assert _security_entries(sync_database, "revoke") == []
    assert _security_entries(sync_database, "grant") == []
    [removed] = _security_entries(sync_database, "user_delete")
    _assert_account_entry(removed, "user_delete", "ed")


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_refused_grant_log_blocks_user_create_and_user_role(
    sync_database: Database[Any], product: str
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "ed", "reader")
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )
    _refuse_log_action(sync_database, "grant")

    created = _invoke(
        product, sync_database, "user", "create", "boss", "--role", "direct"
    )
    assert created.exit_code != 0
    assert "the edit log cannot be written" in created.output
    assert "Fix the edit log" in created.output
    assert _user_line(product, sync_database, "boss") is None
    assert _security_entries(sync_database, "grant") == []

    promoted = _invoke(product, sync_database, "user", "role", "ed", "direct")
    assert promoted.exit_code != 0
    assert "the edit log cannot be written" in promoted.output
    assert "Fix the edit log" in promoted.output
    ed_line = _user_line(product, sync_database, "ed")
    assert ed_line is not None
    assert "reader" in ed_line
    assert _security_entries(sync_database, "grant") == []


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_refused_revoke_log_blocks_user_role_and_user_delete(
    sync_database: Database[Any], product: str
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "boss", "direct")
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )
    _refuse_log_action(sync_database, "revoke")

    demoted = _invoke(product, sync_database, "user", "role", "boss", "reader")
    assert demoted.exit_code != 0
    assert "the edit log cannot be written" in demoted.output
    assert "Fix the edit log" in demoted.output
    boss_line = _user_line(product, sync_database, "boss")
    assert boss_line is not None
    assert "direct" in boss_line
    assert _security_entries(sync_database, "revoke") == []

    deleted = _invoke(product, sync_database, "user", "delete", "boss")
    assert deleted.exit_code != 0
    assert "the edit log cannot be written" in deleted.output
    assert "Fix the edit log" in deleted.output
    assert _user_line(product, sync_database, "boss") is not None
    assert _security_entries(sync_database, "revoke") == []


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_failed_last_administrator_role_and_delete_leave_no_done_revoke(
    sync_database: Database[Any], product: str
) -> None:
    _create_roles(product, sync_database)
    made = _invoke(
        product,
        sync_database,
        "user",
        "create",
        "root",
        "--role",
        "admin",
        "--password",
        stdin="a long password\na long password\n",
    )
    assert made.exit_code == 0, made.output
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    demoted = _invoke(product, sync_database, "user", "role", "root", "reader")
    assert demoted.exit_code != 0
    assert "administrator" in demoted.output.lower()
    assert _security_entries(sync_database, "revoke") == []
    [role_refused] = _security_entries(sync_database, "user_roles")
    assert role_refused["status"] == "failed"
    root_line = _user_line(product, sync_database, "root")
    assert root_line is not None
    assert "admin" in root_line

    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )
    deleted = _invoke(product, sync_database, "user", "delete", "root")
    assert deleted.exit_code != 0
    assert "administrator" in deleted.output.lower()
    assert _security_entries(sync_database, "revoke") == []
    [del_refused] = _security_entries(sync_database, "user_delete")
    assert del_refused["status"] == "failed"
    assert _user_line(product, sync_database, "root") is not None


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_failed_user_create_and_unknown_targets_leave_no_done_right_entry(
    sync_database: Database[Any], product: str
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "boss", "direct")
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    dup = _invoke(
        product, sync_database, "user", "create", "boss", "--role", "direct"
    )
    assert dup.exit_code != 0
    assert "already exists" in dup.output
    [dup_grant] = _security_entries(sync_database, "grant")
    assert dup_grant["status"] == "failed"

    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )
    missing_role_create = _invoke(
        product, sync_database, "user", "create", "ann", "--role", "missing"
    )
    assert missing_role_create.exit_code != 0
    assert "missing" in missing_role_create.output
    assert _security_entries(sync_database, "grant") == []

    missing_user_role = _invoke(
        product, sync_database, "user", "role", "ghost", "direct"
    )
    assert missing_user_role.exit_code != 0
    assert "ghost" in missing_user_role.output
    assert _security_entries(sync_database, "grant") == []

    missing_role_change = _invoke(
        product, sync_database, "user", "role", "boss", "missing"
    )
    assert missing_role_change.exit_code != 0
    assert "missing" in missing_role_change.output
    assert _security_entries(sync_database, "revoke") == []

    missing_user_delete = _invoke(
        product, sync_database, "user", "delete", "ghost"
    )
    assert missing_user_delete.exit_code != 0
    assert "ghost" in missing_user_delete.output
    assert _security_entries(sync_database, "revoke") == []


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_stale_deleted_role_name_on_user_does_not_crash_role_or_delete(
    sync_database: Database[Any], product: str
) -> None:
    _create_roles(product, sync_database)
    _create_user(product, sync_database, "ed", "reader")
    users_store = sync_database[f"{SERVICE_COLLECTION}_users"]
    updated = users_store.update_one(
        {"name": "ed"}, {"$set": {"roles": ["ghost_role"]}}
    )
    assert updated.matched_count == 1
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    promoted = _invoke(product, sync_database, "user", "role", "ed", "direct")
    assert promoted.exit_code == 0, promoted.output
    [grant] = _security_entries(sync_database, "grant")
    _assert_right_entry(grant, "grant", "ed")
    [changed] = _security_entries(sync_database, "user_roles")
    _assert_account_entry(changed, "user_roles", "ed")

    updated = users_store.update_one(
        {"name": "ed"}, {"$set": {"roles": ["ghost_role", "direct"]}}
    )
    assert updated.matched_count == 1
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    demoted = _invoke(product, sync_database, "user", "role", "ed", "reader")
    assert demoted.exit_code == 0, demoted.output
    [revoke] = _security_entries(sync_database, "revoke")
    _assert_right_entry(revoke, "revoke", "ed")

    updated = users_store.update_one(
        {"name": "ed"}, {"$set": {"roles": ["ghost_role", "direct"]}}
    )
    assert updated.matched_count == 1
    sync_database[journal_collection(SERVICE_COLLECTION)].delete_many(
        {"security": True}
    )

    deleted = _invoke(product, sync_database, "user", "delete", "ed")
    assert deleted.exit_code == 0, deleted.output
    [del_revoke] = _security_entries(sync_database, "revoke")
    _assert_right_entry(del_revoke, "revoke", "ed")
    [removed] = _security_entries(sync_database, "user_delete")
    _assert_account_entry(removed, "user_delete", "ed")

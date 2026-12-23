"""Feature tests for `beanie mcp` user, role, and token CLI commands."""

import datetime as dt
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")

SERVICE_COLLECTION = "_beanie_admin"


def _run(
    sync_database: Database[Any], *args: str, input: str | None = None
) -> Any:
    return CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            *args,
        ],
        input=input,
    )


def test_listing_writes_nothing(sync_database: Database[Any]) -> None:
    for command in (("role", "list"), ("user", "list")):
        result = _run(sync_database, *command)
        assert result.exit_code == 0, result.output
    assert not [
        name
        for name in sync_database.list_collection_names()
        if name.startswith(SERVICE_COLLECTION)
    ]


def test_built_in_role_is_listed_and_cannot_be_deleted(
    sync_database: Database[Any],
) -> None:
    listed = _run(sync_database, "role", "list").output
    assert "admin" in listed
    removed = _run(sync_database, "role", "delete", "admin")
    assert removed.exit_code != 0
    assert "built-in" in removed.output


def test_custom_role_is_created_listed_and_deleted(
    sync_database: Database[Any],
) -> None:
    made = _run(
        sync_database,
        "role",
        "create",
        "support",
        "--mode",
        "read-only",
        "--collections",
        "non-sensitive",
    )
    assert made.exit_code == 0, made.output
    listed = _run(sync_database, "role", "list").output
    assert "support" in listed
    assert "collections non_sensitive" in listed
    assert _run(sync_database, "role", "delete", "support").exit_code == 0
    assert "support" not in _run(sync_database, "role", "list").output


def test_role_from_preset_is_shown(
    sync_database: Database[Any],
) -> None:
    made = _run(
        sync_database,
        "role",
        "create",
        "sales",
        "--preset",
        "viewer",
    )
    assert made.exit_code == 0, made.output
    line = next(
        row
        for row in _run(sync_database, "role", "list").output.splitlines()
        if row.startswith("sales")
    )
    assert "preset viewer" in line


def test_user_creation_assigns_role_and_prints_next_step_hint(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "editor", "--preset", "editor")
    result = _run(sync_database, "user", "create", "ann", "--role", "editor")
    assert result.exit_code == 0, result.output
    assert "token create ann" in result.output
    listed = _run(sync_database, "user", "list").output
    assert "ann" in listed
    assert "editor" in listed
    assert "no password" in listed


def test_user_with_unknown_role_is_refused_with_known_roles(
    sync_database: Database[Any],
) -> None:
    result = _run(sync_database, "user", "create", "ann", "--role", "ghost")
    assert result.exit_code != 0
    assert "no role" in result.output
    assert "admin" in result.output
    assert "`add`" not in result.output


def test_password_is_prompted_twice_and_stored_hashed(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    result = _run(
        sync_database,
        "user",
        "create",
        "ann",
        "--role",
        "viewer",
        "--password",
        input="a long enough pass\na long enough pass\n",
    )
    assert result.exit_code == 0, result.output
    stored = sync_database[f"{SERVICE_COLLECTION}_users"].find_one(
        {"name": "ann"}
    )
    assert stored is not None
    assert stored["password_hash"].startswith("beanie_scrypt$")
    assert "long enough" not in str(stored)
    assert "password" in _run(sync_database, "user", "list").output


def test_password_can_be_changed_and_unknown_user_is_refused(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _run(sync_database, "user", "create", "ann", "--role", "viewer")
    first = sync_database[f"{SERVICE_COLLECTION}_users"].find_one(
        {"name": "ann"}
    )
    assert first is not None
    assert "password_hash" not in first or not first["password_hash"]
    changed = _run(
        sync_database,
        "user",
        "password",
        "ann",
        input="a long enough pass\na long enough pass\n",
    )
    assert changed.exit_code == 0, changed.output
    assert "Password of ann changed." in changed.output
    stored = sync_database[f"{SERVICE_COLLECTION}_users"].find_one(
        {"name": "ann"}
    )
    assert stored is not None
    assert stored["password_hash"].startswith("beanie_scrypt$")
    assert "long enough" not in str(stored)

    missing = _run(
        sync_database,
        "user",
        "password",
        "nobody",
        input="a long enough pass\na long enough pass\n",
    )
    assert missing.exit_code != 0
    assert "no user" in missing.output
    assert "changed" not in missing.output


def test_user_role_can_change_and_user_can_be_deleted(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _run(sync_database, "role", "create", "editor", "--preset", "editor")
    _run(sync_database, "user", "create", "ann", "--role", "viewer")
    assert _run(sync_database, "user", "role", "ann", "editor").exit_code == 0
    assert "editor" in _run(sync_database, "user", "list").output
    assert _run(sync_database, "user", "delete", "ann").exit_code == 0
    assert "No users" in _run(sync_database, "user", "list").output
    gone = _run(sync_database, "user", "delete", "ann")
    assert gone.exit_code != 0
    assert "no user" in gone.output
    assert " add" not in gone.output


def test_token_is_shown_once_and_only_its_hash_is_stored(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "editor", "--preset", "editor")
    _run(sync_database, "user", "create", "ann", "--role", "editor")
    result = _run(
        sync_database,
        "token",
        "create",
        "ann",
        "--name",
        "laptop",
        "--scope",
        "read",
        "--scope",
        "insert",
        "--scope",
        "update",
        "--expires",
        "2099-01-31",
    )
    assert result.exit_code == 0, result.output
    secret = next(w for w in result.output.split() if w.startswith("bmcp_"))
    assert secret not in str(
        list(sync_database[f"{SERVICE_COLLECTION}_tokens"].find())
    )
    assert "2099-01-31" in result.output
    listed = _run(sync_database, "token", "list", "ann").output
    assert "laptop" in listed
    assert "update" in listed
    assert "until 2099-01-31" in listed
    assert "never used" in listed
    assert secret not in listed


def test_bad_token_expiry_is_refused_with_valid_forms(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _run(sync_database, "user", "create", "ann", "--role", "viewer")
    result = _run(
        sync_database,
        "token",
        "create",
        "ann",
        "--name",
        "laptop",
        "--expires",
        "soon",
    )
    assert result.exit_code != 0
    assert "90d" in result.output


def test_token_can_be_revoked_and_second_revoke_fails(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _run(sync_database, "user", "create", "ann", "--role", "viewer")
    _run(sync_database, "token", "create", "ann", "--name", "laptop")
    assert (
        _run(sync_database, "token", "revoke", "ann", "laptop").exit_code == 0
    )
    assert "no tokens" in _run(sync_database, "token", "list", "ann").output
    again = _run(sync_database, "token", "revoke", "ann", "laptop")
    assert again.exit_code != 0
    assert "no token" in again.output


@pytest.mark.parametrize("group", ["mcp", "admin"])
def test_token_delete_is_not_a_command_and_writes_nothing(
    sync_database: Database[Any], group: str
) -> None:
    result = CliRunner().invoke(
        cli,
        [
            group,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "token",
            "delete",
            "ann",
            "laptop",
        ],
    )
    assert result.exit_code == 2
    assert "No such command" in result.output
    assert not [
        name
        for name in sync_database.list_collection_names()
        if name.startswith("_beanie")
    ]


def test_chosen_service_collection_from_config_is_used(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    path = tmp_path / "beanie.toml"
    path.write_text(
        "[policy]\nservice_collection = 'my_service'\n", encoding="utf-8"
    )
    result = _run(
        sync_database,
        "--config",
        str(path),
        "user",
        "create",
        "ann",
        "--role",
        "admin",
    )
    assert result.exit_code == 0, result.output
    assert "my_service_users" in sync_database.list_collection_names()
    assert not [
        name
        for name in sync_database.list_collection_names()
        if name.startswith(SERVICE_COLLECTION)
    ]


def test_token_list_shows_current_endless_and_last_used_tokens(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "editor", "--preset", "editor")
    _run(sync_database, "user", "create", "ann", "--role", "editor")
    future = dt.datetime.now(dt.UTC).date() + dt.timedelta(days=30)
    assert (
        _run(
            sync_database,
            "token",
            "create",
            "ann",
            "--name",
            "current",
            "--expires",
            future.isoformat(),
        ).exit_code
        == 0
    )
    assert (
        _run(
            sync_database,
            "token",
            "create",
            "ann",
            "--name",
            "endless",
            "--expires",
            "never",
        ).exit_code
        == 0
    )
    sync_database[f"{SERVICE_COLLECTION}_tokens"].update_one(
        {"name": "current"},
        {"$set": {"last_used": dt.datetime(2026, 1, 2, 3, 4, tzinfo=dt.UTC)}},
    )
    result = _run(sync_database, "token", "list", "ann")
    assert result.exit_code == 0, result.output
    rows = {row.split()[0]: row for row in result.output.splitlines()}
    assert f"until {future.isoformat()}" in rows["current"]
    assert "last used 2026-01-02 03:04" in rows["current"]
    assert "never expires" in rows["endless"]
    assert "never used" in rows["endless"]


def test_token_list_shows_same_as_its_person_for_unrestricted_admin_token(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "user", "create", "root", "--role", "admin")
    assert (
        _run(
            sync_database,
            "token",
            "create",
            "root",
            "--name",
            "report",
        ).exit_code
        == 0
    )
    result = _run(sync_database, "token", "list", "root")
    assert result.exit_code == 0, result.output
    assert "Same as its person" in result.output


def test_token_list_omits_expired_tokens(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "editor", "--preset", "editor")
    _run(sync_database, "user", "create", "ann", "--role", "editor")
    future = dt.datetime.now(dt.UTC).date() + dt.timedelta(days=30)
    assert (
        _run(
            sync_database,
            "token",
            "create",
            "ann",
            "--name",
            "active",
            "--expires",
            future.isoformat(),
        ).exit_code
        == 0
    )
    assert (
        _run(
            sync_database,
            "token",
            "create",
            "ann",
            "--name",
            "stale",
            "--expires",
            future.isoformat(),
        ).exit_code
        == 0
    )
    past = dt.datetime.now(dt.UTC) - dt.timedelta(days=2)
    sync_database[f"{SERVICE_COLLECTION}_tokens"].update_one(
        {"name": "stale"},
        {"$set": {"expires_at": past}},
    )
    result = _run(sync_database, "token", "list", "ann")
    assert result.exit_code == 0, result.output
    assert "active" in result.output
    assert f"until {future.isoformat()}" in result.output
    assert "stale" not in result.output
    assert "expired" not in result.output

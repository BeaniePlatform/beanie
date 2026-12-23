"""Feature tests ensuring CLI commands never leave the server without an administrator."""

from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")

LAST_ADMIN_TEXT = "this is the last administrator"


def _run(sync_database: Database[Any], *args: str) -> Any:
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
    )


def _administrator(sync_database: Database[Any], name: str) -> None:
    """An administrator who can sign in: it holds a token."""
    _run(sync_database, "user", "create", name, "--role", "admin")
    _run(sync_database, "token", "create", name, "--name", "ci")


def test_only_administrator_cannot_get_a_lower_role(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _administrator(sync_database, "root")
    result = _run(sync_database, "user", "role", "root", "viewer")
    assert result.exit_code != 0
    assert LAST_ADMIN_TEXT in result.output
    listed = _run(sync_database, "user", "list").output
    assert "admin" in listed
    assert "viewer" not in listed


def test_only_administrator_cannot_be_deleted(
    sync_database: Database[Any],
) -> None:
    _administrator(sync_database, "root")
    result = _run(sync_database, "user", "delete", "root")
    assert result.exit_code != 0
    assert LAST_ADMIN_TEXT in result.output
    assert "root" in _run(sync_database, "user", "list").output


def test_with_a_second_administrator_both_commands_work(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _administrator(sync_database, "root")
    _administrator(sync_database, "sam")
    assert _run(sync_database, "user", "role", "sam", "viewer").exit_code == 0
    # sam is no longer an administrator, so root is the last one again
    refused = _run(sync_database, "user", "delete", "root")
    assert refused.exit_code != 0
    assert LAST_ADMIN_TEXT in refused.output
    _run(sync_database, "user", "role", "sam", "admin")
    assert _run(sync_database, "user", "delete", "root").exit_code == 0
    assert "root" not in _run(sync_database, "user", "list").output


def test_keeping_admin_role_is_allowed_and_admin_preset_cannot_be_cloned(
    sync_database: Database[Any],
) -> None:
    _administrator(sync_database, "root")
    refused = _run(
        sync_database, "role", "create", "boss", "--preset", "admin"
    )
    assert refused.exit_code != 0
    assert "admin" in refused.output
    assert _run(sync_database, "user", "role", "root", "admin").exit_code == 0
    gone = _run(sync_database, "user", "delete", "root")
    assert gone.exit_code != 0
    assert LAST_ADMIN_TEXT in gone.output


def test_ordinary_user_can_still_be_changed_and_deleted(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _run(sync_database, "role", "create", "editor", "--preset", "editor")
    _administrator(sync_database, "root")
    _run(sync_database, "user", "create", "ann", "--role", "editor")
    assert _run(sync_database, "user", "role", "ann", "viewer").exit_code == 0
    assert _run(sync_database, "user", "delete", "ann").exit_code == 0


def test_an_administrator_who_cannot_sign_in_is_not_the_last_one(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "user", "create", "bot", "--role", "admin")
    _administrator(sync_database, "root")
    refused = _run(sync_database, "user", "delete", "root")
    assert refused.exit_code != 0
    assert LAST_ADMIN_TEXT in refused.output
    assert _run(sync_database, "user", "delete", "bot").exit_code == 0


def test_only_token_of_the_only_administrator_cannot_be_revoked(
    sync_database: Database[Any],
) -> None:
    _administrator(sync_database, "root")
    result = _run(sync_database, "token", "revoke", "root", "ci")
    assert result.exit_code != 0
    assert "this is the last way in of the last administrator" in result.output
    assert "ci" in _run(sync_database, "token", "list", "root").output
    _run(sync_database, "token", "create", "root", "--name", "spare")
    assert _run(sync_database, "token", "revoke", "root", "ci").exit_code == 0

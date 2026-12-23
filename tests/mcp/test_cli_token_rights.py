"""Feature tests for `token create` rights options on `beanie mcp` and `beanie admin`."""

from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")


def _run(sync_database: Database[Any], *args: str, group: str = "mcp") -> Any:
    return CliRunner().invoke(
        cli,
        [
            group,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            *args,
        ],
    )


def test_token_is_created_with_named_rights(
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
    )
    assert result.exit_code == 0, result.output
    assert "read" in result.output
    assert "insert" in result.output
    listed = _run(sync_database, "token", "list", "ann").output
    assert "read" in listed
    assert "insert" in listed
    assert "update" not in listed


def test_right_above_role_is_refused_and_no_token_is_created(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "viewer", "--preset", "viewer")
    _run(sync_database, "user", "create", "bob", "--role", "viewer")
    result = _run(
        sync_database,
        "token",
        "create",
        "bob",
        "--name",
        "laptop",
        "--scope",
        "update",
    )
    assert result.exit_code != 0
    assert "update" in result.output or "Change" in result.output
    assert "no tokens" in _run(sync_database, "token", "list", "bob").output


def test_unknown_right_names_the_valid_rights(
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
        "--scope",
        "fly",
    )
    assert result.exit_code != 0
    assert "read" in result.output


def test_token_with_no_rights_flag_matches_its_user(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "editor", "--preset", "editor")
    _run(sync_database, "user", "create", "ann", "--role", "editor")
    _run(sync_database, "token", "create", "ann", "--name", "laptop")
    listed = _run(sync_database, "token", "list", "ann").output
    assert "Same as its person" in listed


@pytest.mark.parametrize("group", ["mcp", "admin"])
def test_token_mode_narrows_user_ceiling(
    sync_database: Database[Any], group: str
) -> None:
    _run(
        sync_database,
        "role",
        "create",
        "editor",
        "--preset",
        "editor",
        group=group,
    )
    _run(
        sync_database, "user", "create", "ann", "--role", "editor", group=group
    )
    result = _run(
        sync_database,
        "token",
        "create",
        "ann",
        "--name",
        "laptop",
        "--scope",
        "read-only",
        group=group,
    )
    assert result.exit_code == 0, result.output
    listed = _run(sync_database, "token", "list", "ann", group=group).output
    assert "read-only" in listed

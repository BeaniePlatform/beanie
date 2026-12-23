"""Feature tests: the command line writes the same per-verb edit-log entries as the panel (BEANI-1286)."""

from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie._rights import every_right
from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")

SERVICE_COLLECTION = "_beanie_admin"
PASSWORD = "an-operator-secret-1"


def _run(
    sync_database: Database[Any], *args: str, text: str | None = None
) -> Any:
    done = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            *args,
        ],
        input=text,
    )
    assert done.exit_code == 0, done.output
    return done


def _log(sync_database: Database[Any]) -> list[dict[str, Any]]:
    return list(
        sync_database[journal_collection(SERVICE_COLLECTION)]
        .find({"security": True})
        .sort("_id")
    )


def _new(
    sync_database: Database[Any], before: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    seen = {entry["_id"] for entry in before}
    return [e for e in _log(sync_database) if e["_id"] not in seen]


def test_each_account_command_writes_the_entry_of_its_verb(
    sync_database: Database[Any],
) -> None:
    steps: list[tuple[tuple[str, ...], str | None, set[str], str]] = [
        (
            ("role", "create", "keepers", "--preset", "viewer"),
            None,
            {"role_rights", "role_collections"},
            "keepers",
        ),
        (
            ("user", "create", "ann", "--role", "keepers", "--password"),
            f"{PASSWORD}\n{PASSWORD}\n",
            {"user_add"},
            "ann",
        ),
        (
            ("role", "create", "helpers", "--preset", "viewer"),
            None,
            {"role_rights", "role_collections"},
            "helpers",
        ),
        (
            ("user", "role", "ann", "helpers"),
            None,
            {"user_roles"},
            "ann",
        ),
        (
            ("user", "password", "ann"),
            f"{PASSWORD}x\n{PASSWORD}x\n",
            {"user_password"},
            "ann",
        ),
        (
            ("token", "create", "ann", "--name", "laptop"),
            None,
            {"token_create"},
            "ann",
        ),
        (("token", "revoke", "ann", "laptop"), None, {"token_revoke"}, "ann"),
        (("user", "delete", "ann"), None, {"user_delete"}, "ann"),
        (("role", "delete", "keepers"), None, {"role_delete"}, "keepers"),
    ]
    for args, text, actions, target in steps:
        before = _log(sync_database)
        _run(sync_database, *args, text=text)
        made = _new(sync_database, before)
        assert {entry["action"] for entry in made} == actions, args
        for entry in made:
            assert entry["status"] == "done", args
            assert entry["user"] is None, args
            assert entry["detail"]["target"] == target, args
            assert entry["detail"]["by"] == "command line", args
            assert PASSWORD not in repr(entry), args


def test_deleting_a_role_with_the_direct_notebook_is_also_a_revoke(
    sync_database: Database[Any],
) -> None:
    _run(
        sync_database,
        "role",
        "create",
        "analysts",
        "--preset",
        "analyst",
        "--notebook-login",
        "analysts",
    )
    before = _log(sync_database)
    _run(sync_database, "role", "delete", "analysts")
    made = _new(sync_database, before)
    assert {entry["action"] for entry in made} == {"revoke", "role_delete"}
    assert {entry["status"] for entry in made} == {"done"}
    assert {entry["detail"]["target"] for entry in made} == {"analysts"}


def test_a_second_entry_that_cannot_be_written_leaves_no_entry_pending(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "keepers", "--preset", "viewer")
    before = _log(sync_database)
    # the log takes the first entry of a save and refuses the others
    sync_database.command(
        "collMod",
        journal_collection(SERVICE_COLLECTION),
        validator={
            "action": {
                "$nin": ["role_collections", "role_extras", "role_for_tokens"]
            }
        },
    )
    refused = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "role",
            "create",
            "keepers",
            "--preset",
            "editor",
            "--exclude-name",
            "secret",
            "--replace",
        ],
    )
    assert refused.exit_code != 0
    made = _new(sync_database, before)
    assert made
    assert {entry["status"] for entry in made} == {"failed"}
    listing = _run(sync_database, "role", "list")
    line = next(x for x in listing.output.splitlines() if "keepers" in x)
    assert "secret" not in line


def test_a_refused_command_leaves_one_failed_entry_and_changes_nothing(
    sync_database: Database[Any],
) -> None:
    _run(sync_database, "role", "create", "keepers", "--preset", "viewer")
    _run(sync_database, "user", "create", "ann", "--role", "keepers")
    before = _log(sync_database)
    again = CliRunner().invoke(
        cli,
        [
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "user",
            "create",
            "ann",
            "--role",
            "keepers",
        ],
    )
    assert again.exit_code != 0
    [entry] = _new(sync_database, before)
    assert entry["action"] == "user_add"
    assert entry["status"] == "failed"


def test_the_docs_say_the_command_line_writes_the_same_entries() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert (
        "write the same entries, with no user and `by: command line`" in page
    )


def test_the_docs_say_the_command_line_ignores_history_false() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert (
        "always write their entries and ignore `history = false`: only the panel refuses account changes when the history is off"
        in page
    )


def test_a_role_with_the_full_set_of_rights_is_refused_before_any_entry(
    sync_database: Database[Any],
) -> None:
    before = _log(sync_database)
    args = [
        "mcp",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "role",
        "create",
        "everything",
        "--mode",
        "full",
        "--collections",
        "all",
        "--notebook-login",
        "any",
    ]
    for right in every_right():
        args += ["--right", right.value]
    refused = CliRunner().invoke(cli, args)
    assert refused.exit_code != 0
    assert _new(sync_database, before) == []

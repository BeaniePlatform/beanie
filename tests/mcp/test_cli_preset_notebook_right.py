"""Characterization: a preset with the notebook right is one grant, and a repeat revokes nothing (BEANI-1286)."""

from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")

SERVICE_COLLECTION = "_beanie_admin"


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


def _entries(
    sync_database: Database[Any], action: str
) -> list[dict[str, Any]]:
    return list(
        sync_database[journal_collection(SERVICE_COLLECTION)].find(
            {"security": True, "action": action}
        )
    )


def test_a_preset_with_the_right_is_one_grant_and_a_repeat_is_no_revoke(
    sync_database: Database[Any],
) -> None:
    make = ("role", "create", "analysts", "--preset", "analyst")
    refused = _run(sync_database, *make)
    assert refused.exit_code != 0
    assert "--notebook-login is required" in refused.output
    assert _entries(sync_database, "grant") == []

    first = _run(sync_database, *make, "--notebook-login", "analysts")
    assert first.exit_code == 0, first.output
    assert "Notebook with direct database access" in first.output
    [grant] = _entries(sync_database, "grant")
    assert grant["detail"]["target"] == "analysts"

    again = _run(
        sync_database, *make, "--notebook-login", "analysts", "--replace"
    )
    assert again.exit_code == 0, again.output
    assert len(_entries(sync_database, "grant")) == 1
    assert _entries(sync_database, "revoke") == []
    listing = _run(sync_database, "role", "list")
    line = next(x for x in listing.output.splitlines() if "analysts" in x)
    assert "direct notebook" in line

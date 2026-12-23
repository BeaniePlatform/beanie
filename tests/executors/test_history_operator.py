"""Feature tests for operator resolution and `--operator` on `history retain`."""

from __future__ import annotations

import datetime as dt
from typing import Any

import click
import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors import _history
from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

SERVICE_COLLECTION = "_beanie_admin"
EMPTY_USER_ENV: dict[str, str | None] = {
    "LOGNAME": None,
    "USER": None,
    "LNAME": None,
    "USERNAME": None,
}


def _seed_journal(sync_database: Database[Any]) -> None:
    sync_database[journal_collection(SERVICE_COLLECTION)].insert_one(
        {
            "security": False,
            "action": "edit",
            "at": dt.datetime.now(dt.UTC) - dt.timedelta(days=1),
        }
    )


def test_resolve_operator_returns_explicit_name_without_calling_lookup() -> (
    None
):
    def broken() -> str:
        raise OSError("No username set in the environment")

    assert _history.resolve_operator("ops-bot", lookup=broken) == "ops-bot"


def test_resolve_operator_returns_lookup_value_when_omitted() -> None:
    assert _history.resolve_operator(None, lookup=lambda: "alice") == "alice"


def test_resolve_operator_rejects_blank_operator_name() -> None:
    with pytest.raises(click.ClickException) as caught:
        _history.resolve_operator("   ", lookup=lambda: "alice")
    assert "--operator" in caught.value.message


@pytest.mark.parametrize(
    "error",
    [
        OSError("No username set in the environment"),
        KeyError("getpwuid(): uid not found: 999999"),
    ],
)
def test_resolve_operator_turns_lookup_failure_into_click_error_with_hint(
    error: Exception,
) -> None:
    def broken() -> str:
        raise error

    with pytest.raises(click.ClickException) as caught:
        _history.resolve_operator(None, lookup=broken)

    assert "give --operator" in caught.value.message
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_history_retain_records_explicit_operator_in_empty_env(
    sync_database: Database[Any], product: str
) -> None:
    _seed_journal(sync_database)
    result = CliRunner(env=EMPTY_USER_ENV).invoke(
        cli,
        [
            product,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "history",
            "retain",
            "--ttl",
            "90d",
            "--yes",
            "--operator",
            "ops-bot",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.output
    entry = sync_database[journal_collection(SERVICE_COLLECTION)].find_one(
        {"security": True, "action": "history_retain"}
    )
    assert entry is not None
    assert entry["user"] == "ops-bot"


def test_history_retain_rejects_blank_operator_on_cli(
    sync_database: Database[Any],
) -> None:
    result = CliRunner(env=EMPTY_USER_ENV).invoke(
        cli,
        [
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "history",
            "retain",
            "--ttl",
            "90d",
            "--yes",
            "--operator",
            "   ",
        ],
    )
    assert result.exit_code == 1, result.output
    assert "--operator" in result.output
    assert "Traceback" not in result.output


def test_history_retain_without_operator_in_empty_env_falls_back_cleanly(
    sync_database: Database[Any],
) -> None:
    _seed_journal(sync_database)
    result = CliRunner(env=EMPTY_USER_ENV).invoke(
        cli,
        [
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "history",
            "retain",
            "--ttl",
            "90d",
            "--yes",
        ],
    )
    assert not isinstance(result.exception, (OSError, KeyError))
    assert "Traceback" not in result.output
    if result.exit_code == 0:
        entry = sync_database[journal_collection(SERVICE_COLLECTION)].find_one(
            {"security": True, "action": "history_retain"}
        )
        assert entry is not None
        assert isinstance(entry["user"], str)
        assert entry["user"]
    else:
        assert result.exit_code == 1
        assert "give --operator" in result.output

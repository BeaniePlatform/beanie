"""Feature tests for database selection from `BEANIE_DB` and its aliases when
`--database` is not given on `beanie admin` and `beanie mcp`."""

import datetime as dt
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

DB_ENV_NAMES = ("BEANIE_DB", "BEANIE_DB_NAME", "BEANIE_DATABASE_NAME")
HISTORY_STORE = "_beanie_admin"


@pytest.fixture(autouse=True)
def clear_database_env(monkeypatch: Any) -> None:
    for name in DB_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _invoke(product: str, *args: str, database_name: str | None = None) -> Any:
    options = ["--connection-string", server_dsn()]
    if database_name is not None:
        options += ["--database", database_name]
    return CliRunner().invoke(cli, [product, *options, *args])


@pytest.mark.parametrize("product", ["mcp", "admin"])
@pytest.mark.parametrize("variable", DB_ENV_NAMES)
def test_the_command_serves_the_database_of_the_variable(
    monkeypatch: Any,
    sync_database: Database[Any],
    product: str,
    variable: str,
) -> None:
    monkeypatch.setenv(variable, sync_database.name)
    result = _invoke(
        product,
        "role",
        "create",
        "support",
        "--mode",
        "read-only",
        "--collections",
        "selected",
        "--select-name",
        "payments",
    )
    assert result.exit_code == 0, result.output
    assert sync_database.list_collection_names()
    listed = _invoke(product, "role", "list", database_name=sync_database.name)
    assert listed.exit_code == 0, listed.output
    assert "support" in listed.output


@pytest.mark.parametrize("product", ["mcp", "admin"])
def test_the_flag_wins_over_the_variable(
    monkeypatch: Any, sync_database: Database[Any], product: str
) -> None:
    monkeypatch.setenv("BEANIE_DB", unique_database_name("ignored_db"))
    result = _invoke(
        product,
        "role",
        "create",
        "support",
        "--mode",
        "read-only",
        "--collections",
        "selected",
        "--select-name",
        "payments",
        database_name=sync_database.name,
    )
    assert result.exit_code == 0, result.output
    assert sync_database.list_collection_names()
    listed = _invoke(product, "role", "list", database_name=sync_database.name)
    assert listed.exit_code == 0, listed.output
    assert "support" in listed.output


@pytest.mark.parametrize("product", ["mcp", "admin"])
@pytest.mark.parametrize("variable", DB_ENV_NAMES)
def test_a_user_and_a_token_are_made_in_the_database_of_the_variable(
    monkeypatch: Any,
    sync_database: Database[Any],
    product: str,
    variable: str,
) -> None:
    monkeypatch.setenv(variable, sync_database.name)
    created_role = _invoke(
        product, "role", "create", "editor", "--preset", "editor"
    )
    assert created_role.exit_code == 0, created_role.output
    made = _invoke(product, "user", "create", "ann", "--role", "editor")
    assert made.exit_code == 0, made.output
    token = _invoke(product, "token", "create", "ann", "--name", "laptop")
    assert token.exit_code == 0, token.output
    assert (
        "ann"
        in _invoke(
            product, "user", "list", database_name=sync_database.name
        ).output
    )
    assert (
        "laptop"
        in _invoke(
            product, "token", "list", "ann", database_name=sync_database.name
        ).output
    )


@pytest.mark.parametrize("product", ["mcp", "admin"])
@pytest.mark.parametrize("variable", DB_ENV_NAMES)
def test_history_retain_works_on_the_database_of_the_variable(
    monkeypatch: Any,
    sync_database: Database[Any],
    product: str,
    variable: str,
) -> None:
    monkeypatch.setenv(variable, sync_database.name)
    at = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
    sync_database[journal_collection(HISTORY_STORE)].insert_one(
        {"security": False, "action": "x", "at": at}
    )
    result = _invoke(product, "history", "retain", "--ttl", "90d", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "would be stamped: 1" in result.output


@pytest.mark.parametrize("product", ["mcp", "admin"])
def test_the_flag_wins_for_users_and_history_too(
    monkeypatch: Any, sync_database: Database[Any], product: str
) -> None:
    monkeypatch.setenv("BEANIE_DB", unique_database_name("ignored_db"))
    created_role = _invoke(
        product,
        "role",
        "create",
        "editor",
        "--preset",
        "editor",
        database_name=sync_database.name,
    )
    assert created_role.exit_code == 0, created_role.output
    made = _invoke(
        product,
        "user",
        "create",
        "ann",
        "--role",
        "editor",
        database_name=sync_database.name,
    )
    assert made.exit_code == 0, made.output
    assert (
        "ann"
        in _invoke(
            product, "user", "list", database_name=sync_database.name
        ).output
    )
    at = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
    sync_database[journal_collection(HISTORY_STORE)].insert_one(
        {"security": False, "action": "x", "at": at}
    )
    retained = _invoke(
        product,
        "history",
        "retain",
        "--ttl",
        "90d",
        "--dry-run",
        database_name=sync_database.name,
    )
    assert retained.exit_code == 0, retained.output
    # account commands write kept security entries; history retain stamps only
    # the journal entry in the database named by --database
    assert (
        sync_database[journal_collection(HISTORY_STORE)].count_documents(
            {"security": True}
        )
        >= 2
    )
    assert (
        sync_database[journal_collection(HISTORY_STORE)].count_documents(
            {"security": False}
        )
        == 1
    )
    assert "would be stamped: 1" in retained.output

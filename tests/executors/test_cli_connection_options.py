"""Feature tests for CLI connection string resolution, `--database` option shape,
and clean error reporting across commands."""

from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

URI_ENV_NAMES = (
    "BEANIE_URI",
    "BEANIE_CONNECTION_URI",
    "BEANIE_CONNECTION_STRING",
    "BEANIE_MONGODB_DSN",
    "BEANIE_MONGODB_URI",
)


@pytest.fixture(autouse=True)
def clear_uri_env(monkeypatch: Any) -> None:
    for name in URI_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "extra_flags, expected_names",
    [
        (
            [
                "--connection-string",
                "{dsn}",
                "--connection-string-file",
                "{file}",
            ],
            ("--connection-string", "--connection-string-file"),
        ),
        (
            [
                "--connection-string",
                "{dsn}",
                "--connection-string-env",
                "MY_URI_VARIABLE",
            ],
            ("--connection-string", "--connection-string-env"),
        ),
        (
            [
                "--connection-string-file",
                "{file}",
                "--connection-string-env",
                "MY_URI_VARIABLE",
            ],
            ("--connection-string-file", "--connection-string-env"),
        ),
        (
            [
                "--connection-string",
                "{dsn}",
                "--connection-string-file",
                "{file}",
                "--connection-string-env",
                "MY_URI_VARIABLE",
            ],
            (
                "--connection-string",
                "--connection-string-file",
                "--connection-string-env",
            ),
        ),
    ],
)
def test_conflicting_connection_string_flags_are_refused_with_usage_error(
    tmp_path: Path,
    monkeypatch: Any,
    sync_database: Database[Any],
    extra_flags: list[str],
    expected_names: tuple[str, ...],
) -> None:
    uri_file = tmp_path / "uri.txt"
    uri_file.write_text(f"{server_dsn()}\n", encoding="utf-8")
    uri_file.chmod(0o600)
    monkeypatch.setenv("MY_URI_VARIABLE", server_dsn())
    resolved_flags = [
        arg.format(dsn=server_dsn(), file=str(uri_file)) for arg in extra_flags
    ]
    result = CliRunner().invoke(
        cli,
        [
            "admin",
            *resolved_flags,
            "--database",
            sync_database.name,
            "user",
            "list",
        ],
    )
    assert result.exit_code == 2, result.output
    for flag_name in expected_names:
        assert flag_name in result.output
    assert "only one" in result.output.lower()
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "command_prefix, command_suffix",
    [
        (["admin"], ["--database", "{db}", "user", "list"]),
        (["mcp"], ["--database", "{db}"]),
        (["inspect"], ["--database", "{db}"]),
        (
            ["notebook", "login-plan"],
            ["--database", "{db}", "--role", "analysts"],
        ),
        (["migrations", "run"], ["--database", "{db}", "--out", "{out}"]),
    ],
)
def test_conflicting_connection_string_flags_are_refused_across_cli_commands(
    tmp_path: Path,
    monkeypatch: Any,
    sync_database: Database[Any],
    command_prefix: list[str],
    command_suffix: list[str],
) -> None:
    uri_file = tmp_path / "uri.txt"
    uri_file.write_text(f"{server_dsn()}\n", encoding="utf-8")
    uri_file.chmod(0o600)
    monkeypatch.setenv("MY_URI_VARIABLE", server_dsn())
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    suffix = [
        arg.format(db=sync_database.name, out=str(migrations_dir))
        for arg in command_suffix
    ]
    result = CliRunner().invoke(
        cli,
        [
            *command_prefix,
            "--connection-string",
            server_dsn(),
            "--connection-string-env",
            "MY_URI_VARIABLE",
            *suffix,
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--connection-string" in result.output
    assert "--connection-string-env" in result.output
    assert "only one" in result.output.lower()
    assert "Traceback" not in result.output


def test_the_connection_string_file_strips_newline(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    uri_file = tmp_path / "uri.txt"
    uri_file.write_text(f"  {server_dsn()}\n", encoding="utf-8")
    uri_file.chmod(0o600)
    result = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string-file",
            str(uri_file),
            "--database",
            sync_database.name,
            "user",
            "list",
        ],
    )
    assert result.exit_code == 0, result.output


def test_the_named_connection_string_env_variable_is_read(
    monkeypatch: Any, sync_database: Database[Any]
) -> None:
    monkeypatch.setenv("MY_URI_VARIABLE", server_dsn())
    result = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string-env",
            "MY_URI_VARIABLE",
            "--database",
            sync_database.name,
            "user",
            "list",
        ],
    )
    assert result.exit_code == 0, result.output


def test_beanie_uri_environment_variable_is_used_as_fallback(
    monkeypatch: Any, sync_database: Database[Any]
) -> None:
    monkeypatch.setenv("BEANIE_URI", server_dsn())
    result = CliRunner().invoke(
        cli,
        [
            "admin",
            "--database",
            sync_database.name,
            "user",
            "list",
        ],
    )
    assert result.exit_code == 0, result.output


def test_missing_connection_string_is_a_clean_error(
    sync_database: Database[Any],
) -> None:
    result = CliRunner().invoke(
        cli,
        ["admin", "--database", sync_database.name, "user", "list"],
    )
    assert result.exit_code == 1
    assert "no connection string" in result.output
    assert "--connection-string-env" in result.output
    assert "--connection-string-file" in result.output
    assert "BEANIE_URI" in result.output
    assert "Traceback" not in result.output


def test_an_empty_uri_file_is_refused_by_name(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    path = tmp_path / "uri.txt"
    path.write_text("  \n", encoding="utf-8")
    path.chmod(0o600)
    result = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string-file",
            str(path),
            "--database",
            sync_database.name,
            "user",
            "list",
        ],
    )
    assert result.exit_code == 1
    assert f"{path} is empty" in result.output
    assert "Traceback" not in result.output


def test_an_unset_named_uri_variable_is_refused_by_name(
    monkeypatch: Any, sync_database: Database[Any]
) -> None:
    monkeypatch.delenv("MY_URI_VARIABLE", raising=False)
    result = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string-env",
            "MY_URI_VARIABLE",
            "--database",
            sync_database.name,
            "user",
            "list",
        ],
    )
    assert result.exit_code == 1
    assert "environment variable MY_URI_VARIABLE is not set" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("command_name", ["admin", "mcp", "inspect"])
def test_the_database_option_has_no_short_form(command_name: str) -> None:
    command = cli.get_command(click.Context(cli), command_name)
    assert command is not None
    database = next(p for p in command.params if p.name == "database")
    assert database.opts == ["--database"]
    assert not any(
        "-d" in p.opts or "-d" in p.secondary_opts for p in command.params
    )


def test_expected_not_found_and_driver_errors_are_clean_messages(
    sync_database: Database[Any],
) -> None:
    not_found = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "user",
            "delete",
            "nobody",
        ],
    )
    assert not_found.exit_code == 1
    assert "Error:" in not_found.output
    assert "nobody" in not_found.output
    assert "Traceback" not in not_found.output

    unreachable = CliRunner().invoke(
        cli,
        [
            "admin",
            "--connection-string",
            closed_dsn(unique_database_name("unreach"), timeout_ms=200),
            "--database",
            sync_database.name,
            "--connect-timeout-ms",
            "200",
            "user",
            "list",
        ],
    )
    assert unreachable.exit_code == 1
    assert "Error:" in unreachable.output
    assert "server selection timeout" in unreachable.output
    assert "Traceback" not in unreachable.output

"""Feature tests for CLI error handling: MCP `[policy]` validation errors,
URI credential scrubbing on `PyMongoError` in `admin` and `compat`, and loud
failure when `--models` contains zero `Document` subclasses."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature

pytest.importorskip("fastapi")
pytest.importorskip("mcp")


def _write_note_module(root: Path, name: str = "cli_err_note_models") -> str:
    (root / f"{name}.py").write_text(
        "from beanie import Document\n\n\n"
        "class Note(Document):\n"
        "    title: str\n",
        encoding="utf-8",
    )
    return name


@pytest.mark.parametrize(
    "setting, value",
    [
        ("default_limit", 0),
        ("max_limit", 0),
        ("max_time_ms", 0),
        ("max_scan_docs", 0),
    ],
)
def test_mcp_invalid_policy_bounds_exits_cleanly_without_traceback(
    tmp_path: Path, setting: str, value: int
) -> None:
    mod = _write_note_module(tmp_path)
    config_file = tmp_path / "bad_policy.toml"
    config_file.write_text(
        f"[policy]\n{setting} = {value}\n", encoding="utf-8"
    )
    result = CliRunner().invoke(
        cli,
        [
            "--root",
            str(tmp_path),
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("cli_mcp_policy"),
            "--models",
            mod,
            "--config",
            str(config_file),
        ],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert "Error:" in result.output
    assert setting in result.output


def test_mcp_policy_settings_error_exits_cleanly_without_traceback(
    tmp_path: Path,
) -> None:
    mod = _write_note_module(tmp_path)
    config_file = tmp_path / "cross_policy.toml"
    config_file.write_text(
        "[policy]\ndefault_limit = 50\nmax_limit = 10\n", encoding="utf-8"
    )
    result = CliRunner().invoke(
        cli,
        [
            "--root",
            str(tmp_path),
            "mcp",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("cli_mcp_policy"),
            "--models",
            mod,
            "--config",
            str(config_file),
        ],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert "Error:" in result.output
    assert "default_limit" in result.output
    assert "max_limit" in result.output


@pytest.mark.parametrize(
    "flags, expected_text, expected_hint",
    [
        (
            ["--run", "server", "--transport", "stdio"],
            "--run server needs --transport http",
            "Add `--transport http`.",
        ),
        (
            ["--run", "local", "--transport", "http", "--host", "0.0.0.0"],
            "local mode on 0.0.0.0",
            "For example `--host 127.0.0.1`.",
        ),
    ],
)
def test_mcp_resolve_run_settings_error_includes_hint(
    flags: list[str], expected_text: str, expected_hint: str
) -> None:
    result = CliRunner().invoke(
        cli,
        ["mcp", "--connection-string", server_dsn(), *flags],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert "Error:" in result.output
    assert expected_text in result.output
    assert expected_hint in result.output


@pytest.mark.parametrize("subcommand", ["admin", "compat"])
def test_admin_and_compat_scrub_uri_credentials_from_startup_errors(
    tmp_path: Path, subcommand: str
) -> None:
    secret_uri = "://".join(("mongodb", "u:hunter2secret@db.example/app"))
    mod = f"cli_scrub_{subcommand}_models"
    if subcommand == "admin":
        _write_note_module(tmp_path, mod)
        args = [
            "--root",
            str(tmp_path),
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            f"bad${secret_uri}",
            "--models",
            mod,
            "--connect-timeout-ms",
            "1000",
        ]
    else:
        (tmp_path / f"{mod}.py").write_text(
            "from beanie import Document\n\n\n"
            "class BadNameNote(Document):\n"
            "    title: str\n\n"
            "    class Settings:\n"
            f"        name = 'bad${secret_uri}'\n"
            "        use_revision = True\n",
            encoding="utf-8",
        )
        args = [
            "--root",
            str(tmp_path),
            "compat",
            "check",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("cli_scrub"),
            "--models",
            mod,
            "--connect-timeout-ms",
            "1000",
        ]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert "hunter2secret" not in result.output
    assert "<redacted-uri>" in result.output


def test_admin_startup_pymongo_error_uses_shared_guarded_handler(
    tmp_path: Path,
) -> None:
    secret_uri = "://".join(("mongodb", "u:hunter2secret@db.example/app"))
    mod = "cli_admin_pymongo_models"
    (tmp_path / f"{mod}.py").write_text(
        "from beanie import Document\n\n\n"
        "class BadNameNote(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        f"        name = 'bad${secret_uri}'\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli,
        [
            "--root",
            str(tmp_path),
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("cli_admin_pymongo"),
            "--models",
            mod,
            "--connect-timeout-ms",
            "1000",
        ],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert "hunter2secret" not in result.output
    assert "Error: invalid name\n" in result.output
    assert "cannot set the models up:" not in result.output


@pytest.mark.parametrize(
    "extra_args",
    [
        ["sensitive", "--models", "empty_models_mod"],
        ["sensitive", "--models", "empty_models_mod", "--format", "json"],
        [
            "compat",
            "check",
            "--models",
            "empty_models_mod",
            "--connection-string",
            "{dsn}",
            "--database",
            "{db}",
        ],
        [
            "compat",
            "upgrade",
            "--models",
            "empty_models_mod",
            "--out",
            "{out}",
            "--dry-run",
            "--connection-string",
            "{dsn}",
            "--database",
            "{db}",
        ],
    ],
)
def test_sensitive_and_compat_refuse_models_module_without_documents(
    tmp_path: Path, extra_args: list[str]
) -> None:
    (tmp_path / "empty_models_mod.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    db_name = unique_database_name("cli_empty_mod")
    resolved = [
        arg.format(dsn=server_dsn(), db=db_name, out=str(mig_dir))
        for arg in extra_args
    ]
    result = CliRunner().invoke(cli, ["--root", str(tmp_path), *resolved])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert "no Beanie documents were found" in result.output
    assert "empty_models_mod" in result.output
    assert "No sensitive fields." not in result.output
    assert "compatible: true" not in result.output

"""Feature tests for `beanie mcp` CLI config loading, flags, and run validation."""

import re
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")


def _invoke(*args: str, env: dict[str, str] | None = None) -> Any:
    return CliRunner().invoke(cli, ["mcp", *args], env=env or {})


def _invoke_with_models(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None
) -> Any:
    """Run `beanie mcp` with a models module, the one thing it requires."""
    (tmp_path / "cli_models.py").write_text(
        "from beanie import Document\n\n\nclass Note(Document):\n    n: int = 0\n",
        encoding="utf-8",
    )
    return CliRunner().invoke(
        cli,
        ["--root", str(tmp_path), "mcp", "--models", "cli_models", *args],
        env=env or {},
    )


def _write_config(tmp_path: Path, text: str) -> str:
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("alow = ['x']\n", "alow"),
        ("[policy]\nalow = ['x']\n", "[policy] alow"),
        ("[nothing]\nx = 1\n", "[nothing] is not a section"),
        ("allow = ['x']\n", "allow is not a setting; the settings are"),
        ("[admin]\nnotebook = true\n", "[admin] notebook must be text"),
        (
            "[policy]\nmax_limit = 'high'\n",
            "[policy] max_limit must be a number",
        ),
        (
            "[policy]\nallow = 'orders'\n",
            "[policy] allow",
        ),
        (
            "[policy]\nquery_time_ms = 2000\n",
            "[policy] query_time_ms is not a setting; the settings are",
        ),
        ("run = 'cloud'\n", "run must be"),
        ("[mcp]\ntransport = 'pipe'\n", "[mcp] transport must be"),
    ],
)
def test_bad_config_file_is_a_clean_error(
    tmp_path: Path, text: str, expected: str
) -> None:
    result = _invoke(
        "--connection-string",
        server_dsn(),
        "--config",
        _write_config(tmp_path, text),
    )
    assert result.exit_code != 0
    assert expected in result.output
    assert "Traceback" not in result.output


def test_missing_config_file_is_a_clean_error(tmp_path: Path) -> None:
    result = _invoke(
        "--connection-string",
        server_dsn(),
        "--config",
        str(tmp_path / "none.toml"),
    )
    assert result.exit_code != 0
    assert "does not exist" in result.output
    assert "Traceback" not in result.output


def test_help_lists_current_options_and_omits_removed_flags() -> None:
    result = _invoke("--help")
    assert result.exit_code == 0, result.output
    for kept in (
        "--config",
        "--models",
        "--run",
        "--transport",
        "--host",
        "--port",
        "--proxy-headers",
        "--forwarded-allow-ips",
        "--max-affected",
        "--max-limit",
        "--service-collection",
        "user",
        "role",
        "token",
        "history",
    ):
        assert kept in result.output
    for gone in (
        "--allow",
        "--deny",
        "--redact",
        "--query-time-ms",
        "--auth",
        "--tokens",
        "--home",
        "--saved-queries",
    ):
        assert not re.search(re.escape(gone) + r"(?![-\w])", result.output)


def test_config_file_from_environment_variable_is_applied(
    sync_database: Database[Any],
    tmp_path: Path,
) -> None:
    path = _write_config(
        tmp_path, "[policy]\nservice_collection = 'env_service'\n"
    )
    result = _invoke(
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "user",
        "create",
        "ann",
        "--role",
        "admin",
        env={"BEANIE_CONFIG": path},
    )
    assert result.exit_code == 0, result.output
    assert "env_service_users" in sync_database.list_collection_names()


def test_cli_flag_beats_config_file(tmp_path: Path) -> None:
    # Config sets run = 'local', but --run server over default stdio must fail
    local_cfg = _write_config(tmp_path, "run = 'local'\n")
    as_server = _invoke_with_models(
        tmp_path,
        "--connection-string",
        server_dsn(),
        "--config",
        local_cfg,
        "--run",
        "server",
    )
    assert as_server.exit_code != 0
    assert "--run server needs --transport http" in as_server.output

    # Config sets run = 'server', but --run local on non-loopback HTTP must fail as local
    server_cfg = _write_config(tmp_path, "run = 'server'\n")
    as_local = _invoke_with_models(
        tmp_path,
        "--connection-string",
        server_dsn(),
        "--config",
        server_cfg,
        "--run",
        "local",
        "--transport",
        "http",
        "--host",
        "example.invalid",
    )
    assert as_local.exit_code != 0
    assert "local mode on example.invalid" in as_local.output


def test_server_mode_over_stdio_is_refused_with_reason(tmp_path: Path) -> None:
    result = _invoke_with_models(
        tmp_path, "--connection-string", server_dsn(), "--run", "server"
    )
    assert result.exit_code != 0
    assert "--run server needs --transport http" in result.output
    assert "Traceback" not in result.output


def test_server_mode_without_users_refuses_and_says_how_to_create_one(
    tmp_path: Path,
    sync_database: Database[Any],
) -> None:
    result = _invoke_with_models(
        tmp_path,
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--run",
        "server",
        "--transport",
        "http",
    )
    assert result.exit_code != 0
    assert "there are no users yet" in result.output
    assert "beanie mcp user create NAME" in result.output
    assert "Traceback" not in result.output


def test_server_mode_with_local_grant_is_refused(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path,
        "run = 'server'\n[mcp]\ntransport = 'http'\n"
        "[mcp.local]\ngrant = ['orders:view']\n",
    )
    result = _invoke("--connection-string", server_dsn(), "--config", path)
    assert result.exit_code != 0
    assert "[mcp.local] grant is not a setting" in result.output
    assert "Traceback" not in result.output


def test_bad_local_grant_in_config_is_refused(tmp_path: Path) -> None:
    path = _write_config(tmp_path, "[mcp.local]\ngrant = ['orders:fly']\n")
    result = _invoke("--connection-string", server_dsn(), "--config", path)
    assert result.exit_code != 0
    assert "[mcp.local] grant is not a setting" in result.output
    assert "Traceback" not in result.output


def test_a_local_write_right_without_view_is_refused_at_startup(
    tmp_path: Path,
) -> None:
    path = _write_config(
        tmp_path, "[mcp.local]\nrights = ['insert', 'update', 'aggregate']\n"
    )
    result = _invoke("--connection-string", server_dsn(), "--config", path)
    assert result.exit_code != 0
    assert "holds Add, Change without View" in result.output
    assert "ask for View" in result.output
    assert "Traceback" not in result.output


def test_model_module_that_fails_to_import_is_a_clean_error() -> None:
    result = _invoke(
        "--connection-string",
        server_dsn(),
        "--models",
        "nonexistent_beanie_mcp_models_module",
    )
    assert result.exit_code != 0
    assert "nonexistent_beanie_mcp_models_module" in result.output
    assert "Traceback" not in result.output


def test_modules_without_beanie_documents_name_the_modules() -> None:
    result = _invoke(
        "--connection-string",
        server_dsn(),
        "--models",
        "json",
        "--models",
        "math",
    )
    assert result.exit_code != 0
    assert "no Beanie documents were found in: json, math" in result.output
    assert "Traceback" not in result.output


def test_config_file_models_setting_is_loaded(tmp_path: Path) -> None:
    path = _write_config(tmp_path, "models = ['json']\n")
    result = _invoke("--connection-string", server_dsn(), "--config", path)
    assert result.exit_code != 0
    assert "no Beanie documents were found in: json" in result.output
    assert "Traceback" not in result.output


def test_shared_config_with_admin_sections_and_mode_is_accepted(
    sync_database: Database[Any],
    tmp_path: Path,
) -> None:
    path = _write_config(
        tmp_path,
        'mode = "full"\n'
        "[policy]\n"
        'service_collection = "shared_mcp_svc"\n'
        "[admin]\n"
        'title = "Ops"\n'
        "[admin.notebook_limits]\n"
        "max_cells = 50\n"
        "[tls]\n"
        'cert = "/tmp/cert.pem"\n'
        'key = "/tmp/key.pem"\n'
        "[mcp]\n"
        'transport = "http"\n'
        "[mcp.local]\n"
        'mode = "read-only"\n',
    )
    result = _invoke(
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--config",
        path,
        "user",
        "create",
        "ann",
        "--role",
        "admin",
    )
    assert result.exit_code == 0, result.output
    assert "shared_mcp_svc_users" in sync_database.list_collection_names()

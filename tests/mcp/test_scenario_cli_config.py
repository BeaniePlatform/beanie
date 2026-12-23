"""Scenarios of `beanie mcp` as a user starts it: run modes, config files and connection strings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from pydantic import ValidationError
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.mcp import McpConfig
from tests.support.database import server_dsn

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")

MODELS = (
    "from beanie import Document\n\n\nclass Note(Document):\n    n: int = 0\n"
)


def _invoke(
    root: Path, *args: str, env: dict[str, str] | None = None
) -> Result:
    """Run `beanie mcp` with a models module in `root`."""
    (root / "scenario_models.py").write_text(MODELS, encoding="utf-8")
    return CliRunner().invoke(
        cli,
        ["--root", str(root), "mcp", "--models", "scenario_models", *args],
        env=env or {},
    )


def test_mcp_33_local_mode_refuses_a_public_host_without_a_traceback(
    tmp_path: Path,
) -> None:
    result = _invoke(
        tmp_path,
        "--connection-string",
        server_dsn(),
        "--transport",
        "http",
        "--host",
        "0.0.0.0",
    )
    assert result.exit_code != 0
    assert "local mode on 0.0.0.0" in result.output
    assert "--host 127.0.0.1" in result.output
    assert "--run server" in result.output
    assert "Traceback" not in result.output


def test_mcp_34_there_is_no_embedded_run_and_server_needs_http(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValidationError) as caught:
        McpConfig(run=RunMode.EMBEDDED)
    assert "the MCP server has no embedded run" in str(caught.value)
    assert "Use RunMode.LOCAL or RunMode.SERVER" in str(caught.value)
    server = _invoke(
        tmp_path,
        "--connection-string",
        server_dsn(),
        "--run",
        "server",
        "--transport",
        "stdio",
    )
    assert server.exit_code != 0
    assert "--run server needs --transport http" in server.output
    assert "`--transport http`" in server.output
    assert "Traceback" not in server.output
    embedded = _invoke(
        tmp_path, "--connection-string", server_dsn(), "--run", "embedded"
    )
    assert embedded.exit_code != 0
    assert "'embedded' is not one of 'local', 'server'" in embedded.output


def _service_collections(db: Database[Any]) -> set[str]:
    return {
        name for name in db.list_collection_names() if name.endswith("_users")
    }


def test_mcp_39_config_and_connection_string_come_from_the_documented_places(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    first = tmp_path / "a.toml"
    first.write_text(
        "[policy]\nservice_collection = 'a_svc'\n", encoding="utf-8"
    )
    second = tmp_path / "b.toml"
    second.write_text(
        "[policy]\nservice_collection = 'b_svc'\n", encoding="utf-8"
    )
    made = _invoke(
        tmp_path,
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--config",
        str(second),
        "user",
        "create",
        "ann",
        "--role",
        "admin",
        env={"BEANIE_CONFIG": str(first)},
    )
    assert made.exit_code == 0, made.output
    assert _service_collections(sync_database) == {"b_svc_users"}
    from_env = _invoke(
        tmp_path,
        "--connection-string-env",
        "CUSTOM_URI",
        "--database",
        sync_database.name,
        "--config",
        str(second),
        "user",
        "list",
        env={"CUSTOM_URI": server_dsn()},
    )
    assert from_env.exit_code == 0, from_env.output
    assert "ann" in from_env.output
    secret = tmp_path / "uri.txt"
    secret.write_text(server_dsn() + "\n", encoding="utf-8")
    os.chmod(secret, 0o600)
    from_file = _invoke(
        tmp_path,
        "--connection-string-file",
        str(secret),
        "--database",
        sync_database.name,
        "--config",
        str(second),
        "user",
        "list",
    )
    assert from_file.exit_code == 0, from_file.output
    assert "ann" in from_file.output
    for text, words in (
        (
            'connection_string = "from-the-file"\n',
            ("connection_string", "not a setting"),
        ),
        ('nosuch_key = "full"\n', ("nosuch_key", "not a setting")),
        (
            "[collections.orders]\nsoft_delete = true\n",
            ("[collections.orders] soft_delete", "Settings.use_soft_delete"),
        ),
    ):
        bad = tmp_path / "bad.toml"
        bad.write_text(text, encoding="utf-8")
        refused = _invoke(
            tmp_path,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--config",
            str(bad),
            "user",
            "list",
        )
        assert refused.exit_code != 0
        for word in words:
            assert word in refused.output
        assert "Traceback" not in refused.output

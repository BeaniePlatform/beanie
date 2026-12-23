"""Feature tests for service_collection minimum length validation on the CLI."""

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")

SHORT_NAME_MESSAGE = (
    "service_collection: String should have at least 3 characters"
)


def _write_config(tmp_path: Path, name: str) -> str:
    path = tmp_path / "beanie.toml"
    path.write_text(
        f"[policy]\nservice_collection = {name!r}\n", encoding="utf-8"
    )
    return str(path)


def _invoke(
    group: str, path: str, sync_database: Database[Any], *args: str
) -> Any:
    return CliRunner().invoke(
        cli,
        [
            group,
            "--config",
            path,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            *args,
        ],
    )


@pytest.mark.parametrize("group", ["mcp", "admin"])
@pytest.mark.parametrize("name", ["", "ab"])
def test_server_command_refuses_short_service_collection_name(
    group: str, name: str, tmp_path: Path, sync_database: Database[Any]
) -> None:
    result = _invoke(group, _write_config(tmp_path, name), sync_database)
    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit)
    assert SHORT_NAME_MESSAGE in result.output
    assert (
        "set service_collection in [policy] of the config file or with "
        "--service-collection)" in result.output
    )
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "args",
    [
        ("user", "create", "ann", "--role", "viewer"),
        ("role", "create", "support", "--preset", "viewer"),
        ("history", "retain", "--ttl", "90d", "--dry-run"),
    ],
)
def test_subcommand_refuses_short_name_and_makes_no_collection(
    args: tuple[str, ...], tmp_path: Path, sync_database: Database[Any]
) -> None:
    result = _invoke(
        "mcp", _write_config(tmp_path, "ab"), sync_database, *args
    )
    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit)
    assert SHORT_NAME_MESSAGE in result.output
    assert not [
        name
        for name in sync_database.list_collection_names()
        if name.startswith("ab")
    ]


def test_three_character_service_collection_name_is_accepted(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    result = _invoke(
        "mcp",
        _write_config(tmp_path, "abc"),
        sync_database,
        "user",
        "create",
        "ann",
        "--role",
        "admin",
    )
    assert result.exit_code == 0, result.output
    assert "abc_users" in sync_database.list_collection_names()

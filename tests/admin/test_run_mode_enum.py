"""
BEANI-2348 S1: the run mode is one enum, `RunMode`, exported from
`beanie.platform.access` and used by the admin panel, the MCP server and both
commands. Pydantic checks the value; there is no second list of the words.
"""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from beanie.exceptions import McpSettingsError
from beanie.executors.cli import cli
from beanie.platform.access import Mode, RunMode
from beanie.platform.admin import AdminConfig
from beanie.platform.mcp._runtime import McpConfig, resolve_run

pytestmark = pytest.mark.unit


def test_the_members_and_their_words() -> None:
    assert [(m.name, m.value) for m in RunMode] == [
        ("LOCAL", "local"),
        ("SERVER", "server"),
        ("EMBEDDED", "embedded"),
    ]
    assert RunMode.__module__ == "beanie.platform.access"
    assert Mode.__module__ == "beanie.platform.access"


def test_admin_config_takes_the_enum_and_defaults_to_local() -> None:
    assert AdminConfig().run is RunMode.LOCAL
    assert AdminConfig(run=RunMode.SERVER).run is RunMode.SERVER
    assert AdminConfig(run=RunMode.EMBEDDED).run is RunMode.EMBEDDED


@pytest.mark.parametrize("value", ["server", "cloud", 1, None])
def test_admin_config_refuses_anything_but_the_enum(value: Any) -> None:
    with pytest.raises(ValidationError, match="run"):
        AdminConfig(run=value)


def test_mcp_config_takes_the_enum_and_defaults_to_local() -> None:
    assert McpConfig().run is RunMode.LOCAL
    assert McpConfig(run=RunMode.SERVER).run is RunMode.SERVER
    bad: Any = "server"
    with pytest.raises(ValidationError, match="run"):
        McpConfig(run=bad)


def test_mcp_config_refuses_the_embedded_run_with_a_hint() -> None:
    with pytest.raises(ValidationError) as caught:
        McpConfig(run=RunMode.EMBEDDED)
    assert "no embedded run" in str(caught.value)
    assert "RunMode.SERVER" in str(caught.value)


def test_resolve_run_takes_and_returns_the_enum() -> None:
    assert resolve_run(RunMode.LOCAL, "stdio", "127.0.0.1") is RunMode.LOCAL
    assert resolve_run(RunMode.SERVER, "http", "0.0.0.0") is RunMode.SERVER
    with pytest.raises(McpSettingsError, match="--transport http"):
        resolve_run(RunMode.SERVER, "stdio", "127.0.0.1")
    with pytest.raises(McpSettingsError, match="--run server"):
        resolve_run(RunMode.LOCAL, "http", "0.0.0.0")


@pytest.mark.parametrize("bad", [RunMode.EMBEDDED, "local", "server", "cloud"])
def test_resolve_run_refuses_embedded_and_non_enum_values_with_hint(
    bad: Any,
) -> None:
    with pytest.raises(McpSettingsError) as caught:
        resolve_run(bad, "stdio", "127.0.0.1")
    assert caught.value.beanie_hint is not None
    assert "RunMode.LOCAL" in caught.value.beanie_hint
    assert "RunMode.SERVER" in caught.value.beanie_hint


def test_the_mcp_command_lists_the_words_of_the_enum_and_refuses_others() -> (
    None
):
    result = CliRunner().invoke(cli, ["mcp", "--help"])
    assert result.exit_code == 0
    assert "local|server" in result.output.replace(" ", "")
    bad = CliRunner().invoke(cli, ["mcp", "--run", "cloud"])
    assert bad.exit_code == 2
    assert "cloud" in bad.output


def test_the_admin_command_offers_local_and_server_only() -> None:
    result = CliRunner().invoke(cli, ["admin", "--help"])
    assert result.exit_code == 0
    assert "local|server" in result.output.replace(" ", "")
    bad = CliRunner().invoke(cli, ["admin", "--run", "embedded"])
    assert bad.exit_code == 2
    assert "embedded" in bad.output

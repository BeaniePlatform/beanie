"""
BEANI-2348 S2: `mode` of `AdminConfig` and `McpConfig` is the enum `Mode`.
Pydantic checks it; there is no hand check and no `Mode.parse` in the config.
"""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from beanie.executors.cli import cli
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Principal,
    Right,
)
from beanie.platform.admin import AdminConfig
from beanie.platform.mcp._runtime import McpConfig, policy_for

pytestmark = pytest.mark.unit


def test_the_defaults_are_members() -> None:
    assert AdminConfig().mode is Mode.FULL
    assert McpConfig().mode is Mode.READ_ONLY


@pytest.mark.parametrize("mode", list(Mode))
def test_both_configs_take_every_member(mode: Mode) -> None:
    assert AdminConfig(mode=mode).mode is mode
    assert McpConfig(mode=mode).mode is mode


@pytest.mark.parametrize(
    "value", ["full", "read_only", "Read-Only", " full", "everything", 1]
)
def test_both_configs_refuse_text_and_unknown_values(value: Any) -> None:
    with pytest.raises(ValidationError, match="mode"):
        AdminConfig(mode=value)
    with pytest.raises(ValidationError, match="mode"):
        McpConfig(mode=value)


def test_the_policy_of_the_server_uses_the_member() -> None:
    assert McpConfig(mode=Mode.NO_DELETE).to_policy().mode is Mode.NO_DELETE


def test_policy_for_keeps_the_member_after_narrowing() -> None:
    role = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.CREATE, Right.EDIT},
    )
    principal = Principal(name="ann", roles=(role,))
    config, _ = policy_for(McpConfig(mode=Mode.FULL), principal)
    assert config.mode is Mode.NO_DELETE


def test_the_admin_command_offers_the_words_of_the_enum() -> None:
    result = CliRunner().invoke(cli, ["admin", "--help"])
    assert result.exit_code == 0
    assert "read-only|no-delete|full" in result.output.replace(" ", "")
    bad = CliRunner().invoke(cli, ["admin", "--mode", "read_only"])
    assert bad.exit_code == 2

"""Feature tests for typed MCP config keys (select_names/prefixes, exclude_names/prefixes, [mcp.local])."""

from __future__ import annotations

from pathlib import Path

import click
import pytest
from pydantic import ValidationError

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.executors import _mcp_server
from beanie.executors._config import config_value, read_config
from beanie.platform.access._role import AccessRole, Collections
from beanie.platform.mcp._runtime import McpConfig

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")


def _load_mcp_toml(tmp_path: Path, text: str) -> click.Context:
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    ctx = click.Context(_mcp_server.mcp_command)
    read_config(ctx, str(path), _mcp_server.CONFIG_SPEC)
    return ctx


def test_mcp_config_uses_select_and_exclude_keys_and_refuses_allow_deny() -> (
    None
):
    cfg = McpConfig(
        select_names=("orders",),
        select_prefixes=("inv_",),
        exclude_names=("inv_secret",),
        exclude_prefixes=("audit_",),
    )
    policy = cfg.to_policy()
    assert policy.collection_allowed("orders") is True
    assert policy.collection_allowed("inv_2026") is True
    assert policy.collection_allowed("inv_secret") is False
    assert policy.collection_allowed("audit_log") is False
    assert policy.collection_allowed("customers") is False

    with pytest.raises(ValidationError, match="allow"):
        McpConfig(**{"allow": (Name("orders"),)})
    with pytest.raises(ValidationError, match="deny"):
        McpConfig(**{"deny": (Name("audit"),)})
    with pytest.raises(ValidationError, match="select_names"):
        McpConfig(select_names=("",))
    with pytest.raises(ValidationError, match="select_prefixes"):
        McpConfig(select_prefixes=("",))
    with pytest.raises(ValidationError, match="exclude_names"):
        McpConfig(exclude_names=("",))
    with pytest.raises(ValidationError, match="exclude_prefixes"):
        McpConfig(exclude_prefixes=("",))


def test_mcp_config_exclude_only_keeps_all_other_collections_allowed() -> None:
    cfg = McpConfig(
        exclude_names=("payments",),
        exclude_prefixes=("audit_",),
    )
    policy = cfg.to_policy()
    assert policy.collection_allowed("orders") is True
    assert policy.collection_allowed("customers") is True
    assert policy.collection_allowed("payments") is False
    assert policy.collection_allowed("audit_log") is False


def test_mcp_toml_policy_select_and_exclude_keys_and_refuses_old_allow_deny(
    tmp_path: Path,
) -> None:
    ctx = _load_mcp_toml(
        tmp_path,
        "[policy]\n"
        'select_names = ["orders", "customers"]\n'
        'select_prefixes = ["inv_"]\n'
        'exclude_names = ["inv_secret"]\n'
        'exclude_prefixes = ["audit_"]\n',
    )
    assert config_value(ctx, "select_names") == ("orders", "customers")
    assert config_value(ctx, "select_prefixes") == ("inv_",)
    assert config_value(ctx, "exclude_names") == ("inv_secret",)
    assert config_value(ctx, "exclude_prefixes") == ("audit_",)

    for old_toml in (
        '[policy]\nallow = [{name = "orders"}]\n',
        '[policy]\ndeny = [{name = "audit"}]\n',
    ):
        with pytest.raises(click.ClickException, match="is not a setting"):
            _load_mcp_toml(tmp_path, old_toml)


def test_mcp_toml_local_section_builds_typed_local_role_and_refuses_old_grant(
    tmp_path: Path,
) -> None:
    empty_ctx = _load_mcp_toml(tmp_path, "")
    assert _mcp_server.local_role_from_config(empty_ctx).name == "local"

    ctx = _load_mcp_toml(
        tmp_path,
        "[mcp.local]\n"
        'mode = "no-delete"\n'
        'collections = "selected"\n'
        'select_names = ["orders"]\n'
        'select_prefixes = ["inv_"]\n'
        'exclude_names = ["inv_secret"]\n'
        'exclude_prefixes = ["audit_"]\n'
        'rights = ["read", "aggregate", "insert"]\n',
    )
    role = _mcp_server.local_role_from_config(ctx)
    assert isinstance(role, AccessRole)
    assert role.mode is Mode.NO_DELETE
    assert role.collections is Collections.SELECTED
    assert role.select == (Name("orders"), Prefix("inv_"))
    assert role.exclude == (Name("inv_secret"), Prefix("audit_"))
    assert role.rights == frozenset({Right.READ, Right.QUERY, Right.CREATE})

    with pytest.raises(click.ClickException, match="is not a setting"):
        _load_mcp_toml(
            tmp_path,
            '[mcp.local]\ngrant = ["orders:view,query"]\n',
        )

    bad_right_ctx = _load_mcp_toml(
        tmp_path,
        '[mcp.local]\nrights = ["orders:view"]\n',
    )
    with pytest.raises(click.ClickException) as exc:
        _mcp_server.local_role_from_config(bad_right_ctx)
    assert "orders:view" in str(exc.value)
    assert Right.READ.value in str(exc.value)
    assert Right.QUERY.value in str(exc.value)

    missing_select_ctx = _load_mcp_toml(
        tmp_path,
        '[mcp.local]\ncollections = "selected"\n',
    )
    with pytest.raises(click.ClickException) as exc2:
        _mcp_server.local_role_from_config(missing_select_ctx)
    assert "select_names" in str(exc2.value)
    assert "select_prefixes" in str(exc2.value)

    empty_select_ctx = _load_mcp_toml(
        tmp_path,
        '[mcp.local]\ncollections = "selected"\nselect_names = [""]\n',
    )
    with pytest.raises(click.ClickException) as exc3:
        _mcp_server.local_role_from_config(empty_select_ctx)
    assert "[mcp.local]" in str(exc3.value)

    select_with_all_ctx = _load_mcp_toml(
        tmp_path,
        '[mcp.local]\ncollections = "all"\nselect_names = ["orders"]\n',
    )
    with pytest.raises(click.ClickException) as exc4:
        _mcp_server.local_role_from_config(select_with_all_ctx)
    assert "selected" in str(exc4.value)


@pytest.mark.parametrize("spelling", ["non-sensitive", "non_sensitive"])
def test_mcp_local_collections_accepts_hyphen_and_underscore(
    tmp_path: Path, spelling: str
) -> None:
    ctx = _load_mcp_toml(
        tmp_path,
        f'[mcp.local]\ncollections = "{spelling}"\n',
    )
    role = _mcp_server.local_role_from_config(ctx)
    assert role.collections is Collections.NON_SENSITIVE

"""Unit tests for `--keys-file` / `--keys-env` / `BEANIE_KEYS` loading and TOML refusal."""

from __future__ import annotations

import base64
import secrets
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner

from beanie.executors._common import resolve_keys
from beanie.executors.cli import cli
from tests.support.database import server_dsn

pytestmark = pytest.mark.unit


def test_resolve_keys_returns_none_when_no_source_given(
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    assert resolve_keys(None, None) is None


def test_resolve_keys_treats_empty_default_env_as_unset(
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("BEANIE_KEYS", "")
    assert resolve_keys(None, None) is None


def test_resolve_keys_loads_standard_base64_from_file(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.delenv("BEANIE_KEYS", raising=False)
    raw = secrets.token_bytes(32)
    path = tmp_path / "root.key"
    path.write_text(
        base64.b64encode(raw).decode("ascii") + "\n", encoding="utf-8"
    )
    path.chmod(0o600)
    keys = resolve_keys(str(path), None)
    assert keys is not None
    assert keys.root.reveal() == raw


def test_resolve_keys_file_overrides_beanie_keys_env(
    tmp_path: Path, monkeypatch: Any
) -> None:
    env_raw = secrets.token_bytes(32)
    file_raw = secrets.token_bytes(32)
    monkeypatch.setenv(
        "BEANIE_KEYS", base64.b64encode(env_raw).decode("ascii")
    )
    path = tmp_path / "override.key"
    path.write_text(
        base64.b64encode(file_raw).decode("ascii") + "\n", encoding="utf-8"
    )
    path.chmod(0o600)
    keys = resolve_keys(str(path), None)
    assert keys is not None
    assert keys.root.reveal() == file_raw


def test_resolve_keys_loads_urlsafe_unpadded_base64_from_named_env(
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv(
        "BEANIE_KEYS",
        base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
    )
    raw = secrets.token_bytes(48)
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    monkeypatch.setenv("CUSTOM_ENCRYPTION_ROOT", encoded)
    keys = resolve_keys(None, "CUSTOM_ENCRYPTION_ROOT")
    assert keys is not None
    assert keys.root.reveal() == raw


def test_resolve_keys_loads_from_default_beanie_keys_env(
    monkeypatch: Any,
) -> None:
    raw = secrets.token_bytes(32)
    monkeypatch.setenv("BEANIE_KEYS", base64.b64encode(raw).decode("ascii"))
    keys = resolve_keys(None, None)
    assert keys is not None
    assert keys.root.reveal() == raw


def test_resolve_keys_refuses_both_file_and_env(tmp_path: Path) -> None:
    path = tmp_path / "root.key"
    path.write_text("unused\n", encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(click.UsageError) as raised:
        resolve_keys(str(path), "BEANIE_KEYS")
    assert "--keys-file" in raised.value.message
    assert "--keys-env" in raised.value.message


def test_resolve_keys_refuses_missing_keys_file(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.key"
    with pytest.raises(click.ClickException) as raised:
        resolve_keys(str(missing), None)
    assert str(missing) in raised.value.message


def test_resolve_keys_refuses_world_readable_keys_file(tmp_path: Path) -> None:
    raw = secrets.token_bytes(32)
    path = tmp_path / "root.key"
    path.write_text(base64.b64encode(raw).decode("ascii"), encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(click.ClickException) as raised:
        resolve_keys(str(path), None)
    assert "chmod 600" in raised.value.message


def test_resolve_keys_refuses_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.key"
    path.write_text("   \n", encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(click.ClickException) as raised:
        resolve_keys(str(path), None)
    assert "empty" in raised.value.message


def test_resolve_keys_refuses_unset_or_empty_named_env(
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("MISSING_KEYS_VAR", raising=False)
    with pytest.raises(click.ClickException) as raised:
        resolve_keys(None, "MISSING_KEYS_VAR")
    assert "MISSING_KEYS_VAR" in raised.value.message

    monkeypatch.setenv("EMPTY_KEYS_VAR", "")
    with pytest.raises(click.ClickException) as raised_empty:
        resolve_keys(None, "EMPTY_KEYS_VAR")
    assert "EMPTY_KEYS_VAR" in raised_empty.value.message


@pytest.mark.parametrize(
    "bad_value",
    ["not-valid-base64!!!SUPERSECRET", "AAAA="],
)
def test_resolve_keys_refuses_invalid_base64_without_echoing_secret(
    monkeypatch: Any, bad_value: str
) -> None:
    monkeypatch.setenv("BEANIE_KEYS", bad_value)
    with pytest.raises(click.ClickException) as raised:
        resolve_keys(None, None)
    assert "base64" in raised.value.message.lower()
    assert bad_value not in raised.value.message


def test_resolve_keys_refuses_short_root_without_echoing_secret(
    monkeypatch: Any,
) -> None:
    short_b64 = base64.b64encode(b"too-short-secret").decode("ascii")
    monkeypatch.setenv("BEANIE_KEYS", short_b64)
    with pytest.raises(click.ClickException) as raised:
        resolve_keys(None, None)
    assert "32 bytes" in raised.value.message
    assert short_b64 not in raised.value.message


@pytest.mark.parametrize(
    "cmd_prefix",
    [["admin"], ["mcp"], ["migrations", "run"]],
)
def test_cli_refuses_conflicting_keys_file_and_keys_env(
    cmd_prefix: list[str], tmp_path: Path
) -> None:
    path = tmp_path / "root.key"
    path.write_text(
        base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        encoding="utf-8",
    )
    path.chmod(0o600)
    result = CliRunner().invoke(
        cli,
        [
            *cmd_prefix,
            "--connection-string",
            server_dsn(),
            "--keys-file",
            str(path),
            "--keys-env",
            "CUSTOM_KEYS",
        ],
    )
    assert result.exit_code == 2
    assert "--keys-file" in result.output
    assert "--keys-env" in result.output


@pytest.mark.parametrize("door", ["admin", "mcp"])
@pytest.mark.parametrize(
    "toml_text, bad_key",
    [
        ('keys = "abcd"\n', "keys"),
        ('keys_file = "/tmp/root.key"\n', "keys_file"),
        ('keys_env = "BEANIE_KEYS"\n', "keys_env"),
        ('[server]\nkeys = "abcd"\n', "[server] keys"),
        ('[admin]\nkeys = "abcd"\n', "[admin] keys"),
        ('[mcp]\nkeys = "abcd"\n', "[mcp] keys"),
        ('[mcp.local]\nkeys = "abcd"\n', "[mcp.local] keys"),
    ],
)
def test_beanie_toml_refuses_encryption_keys(
    door: str, toml_text: str, bad_key: str, tmp_path: Path
) -> None:
    cfg = tmp_path / "beanie.toml"
    cfg.write_text(toml_text, encoding="utf-8")
    result = CliRunner().invoke(cli, [door, "--config", str(cfg)])
    assert result.exit_code == 1
    assert bad_key in result.output
    assert "--keys-file" in result.output or "BEANIE_KEYS" in result.output
    assert "Traceback" not in result.output

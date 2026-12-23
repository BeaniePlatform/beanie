"""Contract tests for TOML config file validation on `beanie admin`, `beanie mcp`,
and `beanie notebook-runner`."""

from pathlib import Path

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli

pytestmark = pytest.mark.contract

pytest.importorskip("mcp")
pytest.importorskip("fastapi")


@pytest.mark.parametrize(
    "command, text, key",
    [
        ("notebook-runner", "require_digest = false\n", "require_digest"),
        ("mcp", "transport = 'http'\n", "transport"),
        ("admin", "tls_cert = 'x'\n", "tls_cert"),
        ("admin", "query_time_ms = 5\n", "query_time_ms"),
    ],
)
def test_a_key_that_was_never_a_setting_gets_the_plain_unknown_message(
    tmp_path: Path, command: str, text: str, key: str
) -> None:
    path = tmp_path / "settings.toml"
    path.write_text(text, encoding="utf-8")
    result = CliRunner().invoke(cli, [command, "--config", str(path)])
    assert result.exit_code == 1
    assert (
        f"{path}: {key} is not a setting; the settings are " in result.output
    )
    assert " is now " not in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("command", ["admin", "mcp", "notebook-runner"])
@pytest.mark.parametrize(
    "refused, expected_hint",
    [
        ("uri", "--connection-string-env"),
        ("uri_env", "command line"),
        ("uri_file", "command line"),
    ],
)
def test_connection_keys_are_refused_in_config_files(
    tmp_path: Path, command: str, refused: str, expected_hint: str
) -> None:
    path = tmp_path / "settings.toml"
    path.write_text(f'{refused} = "x"\n', encoding="utf-8")
    result = CliRunner().invoke(cli, [command, "--config", str(path)])
    assert result.exit_code == 1
    assert f"{path}: {refused}:" in result.output
    assert expected_hint in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("command", ["admin", "mcp"])
def test_an_unknown_section_names_the_known_sections(
    tmp_path: Path, command: str
) -> None:
    path = tmp_path / "settings.toml"
    path.write_text("[unknown_section]\na = 1\n", encoding="utf-8")
    result = CliRunner().invoke(cli, [command, "--config", str(path)])
    assert result.exit_code == 1
    assert "[unknown_section] is not a section; the sections are " in (
        result.output
    )
    assert "Traceback" not in result.output


def test_a_wrong_value_type_is_refused_with_the_expected_kind(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.toml"
    path.write_text('[server]\nport = "eighty"\n', encoding="utf-8")
    result = CliRunner().invoke(cli, ["admin", "--config", str(path)])
    assert result.exit_code == 1
    assert "[server] port must be a number" in result.output
    assert "Traceback" not in result.output


def test_a_missing_config_file_is_a_clean_message(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    result = CliRunner().invoke(cli, ["admin", "--config", str(missing)])
    assert result.exit_code == 1
    assert f"the config file {missing} does not exist" in result.output
    assert "Traceback" not in result.output


def test_a_config_file_that_is_not_text_is_a_message(tmp_path: Path) -> None:
    path = tmp_path / "binary.toml"
    path.write_bytes(b"\xff\xfe\x00")
    result = CliRunner().invoke(cli, ["admin", "--config", str(path)])
    assert result.exit_code == 1
    assert f"cannot read {path}:" in result.output
    assert "utf-8" in result.output.lower()
    assert "Traceback" not in result.output


@pytest.mark.parametrize("command", ["admin", "mcp"])
@pytest.mark.parametrize("flag", ["true", "false"])
def test_history_key_in_config_does_not_break_history_commands(
    tmp_path: Path, command: str, flag: str
) -> None:
    path = tmp_path / "settings.toml"
    path.write_text(f"[policy]\nhistory = {flag}\n", encoding="utf-8")
    result = CliRunner().invoke(
        cli, [command, "--config", str(path), "history", "retain", "--help"]
    )
    assert result.exit_code == 0, result.output
    assert not isinstance(result.exception, AttributeError)
    assert "Traceback" not in result.output
    assert "--ttl" in result.output


@pytest.mark.parametrize(
    "command, text, label",
    [
        (
            "admin",
            "[policy]\ndefault_limit = 12.5\n",
            "[policy] default_limit",
        ),
        (
            "admin",
            "[policy]\ndefault_limit = true\n",
            "[policy] default_limit",
        ),
        ("admin", "[policy]\nmax_limit = 0.5\n", "[policy] max_limit"),
        ("mcp", "[policy]\nmax_limit = 0.5\n", "[policy] max_limit"),
    ],
)
def test_float_and_bool_are_refused_for_integer_config_keys(
    tmp_path: Path, command: str, text: str, label: str
) -> None:
    path = tmp_path / "settings.toml"
    path.write_text(text, encoding="utf-8")
    result = CliRunner().invoke(cli, [command, "--config", str(path)])
    assert result.exit_code == 1
    assert f"{label} must be" in result.output
    assert "Traceback" not in result.output

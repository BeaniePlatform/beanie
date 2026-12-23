"""Every operational setting of the limits, the policy and the journal is
reachable the same three ways on `beanie admin` and `beanie mcp`: in Python
(the config class), in the TOML file and as a flag on the command line. The
three ways give the same value and refuse a wrong one with the same check."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from beanie.executors._admin_server import PANEL_SETTINGS, admin_command
from beanie.executors._config import (
    META_KEY,
    OPERATIONAL,
    SERVER_SETTINGS,
    Setting,
    shared_settings,
)
from beanie.executors._mcp_server import mcp_command
from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.access._journal import Keep
from beanie.platform.access._settings import DoorSettings
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

DOORS = ["admin", "mcp"]
COMMANDS = {"admin": admin_command, "mcp": mcp_command}

# name, the value in Python, the flag words, the TOML line, [section or None]
CASES: list[tuple[str, Any, tuple[str, ...], str, str | None]] = [
    (
        "default_limit",
        5,
        ("--default-limit", "5"),
        "default_limit = 5",
        "policy",
    ),
    ("max_limit", 50, ("--max-limit", "50"), "max_limit = 50", "policy"),
    (
        "max_time_ms",
        3000,
        ("--max-time-ms", "3000"),
        "max_time_ms = 3000",
        "policy",
    ),
    (
        "max_scan_docs",
        500,
        ("--max-scan-docs", "500"),
        "max_scan_docs = 500",
        "policy",
    ),
    ("max_affected", 7, ("--max-affected", "7"), "max_affected = 7", "policy"),
    (
        "allow_hard_delete",
        True,
        ("--allow-hard-delete",),
        "allow_hard_delete = true",
        "policy",
    ),
    (
        "select_names",
        ("a", "b"),
        ("--select-names", "a", "--select-names", "b"),
        'select_names = ["a", "b"]',
        "policy",
    ),
    (
        "select_prefixes",
        ("p_",),
        ("--select-prefixes", "p_"),
        'select_prefixes = ["p_"]',
        "policy",
    ),
    (
        "exclude_names",
        ("x",),
        ("--exclude-names", "x"),
        'exclude_names = ["x"]',
        "policy",
    ),
    (
        "exclude_prefixes",
        ("tmp_",),
        ("--exclude-prefixes", "tmp_"),
        'exclude_prefixes = ["tmp_"]',
        "policy",
    ),
    (
        "service_collection",
        "svc_data",
        ("--service-collection", "svc_data"),
        'service_collection = "svc_data"',
        "policy",
    ),
    ("history", False, ("--no-history",), "history = false", "policy"),
    (
        "history_ttl",
        timedelta(days=30),
        ("--history-ttl", "P30D"),
        'history_ttl = "P30D"',
        "policy",
    ),
    (
        "history_ttl",
        Keep.FOREVER,
        ("--history-ttl", "forever"),
        'history_ttl = "forever"',
        "policy",
    ),
    (
        "history_memory_entries",
        500,
        ("--history-memory-entries", "500"),
        "history_memory_entries = 500",
        "policy",
    ),
]
IDS = [f"{c[0]}-{i}" for i, c in enumerate(CASES)]


def _toml(tmp_path: Path, line: str, section: str | None) -> str:
    text = f"[{section}]\n{line}\n" if section else f"{line}\n"
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _settings(door: str, *args: str) -> dict[str, Any]:
    """The settings the command hands to its config, read from the real
    parse of the command line and the file."""
    command = COMMANDS[door]
    ctx = command.make_context(door, list(args))
    return shared_settings(ctx)


def _config(door: str, **given: Any) -> DoorSettings:
    if door == "admin":
        from beanie.platform.admin import AdminConfig

        return AdminConfig(**given)
    from beanie.platform.mcp import McpConfig

    return McpConfig(**given)


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("name, value, flags, line, section", CASES, ids=IDS)
def test_a_setting_has_the_same_value_in_python_toml_and_the_flag(
    door: str,
    name: str,
    value: Any,
    flags: tuple[str, ...],
    line: str,
    section: str | None,
    tmp_path: Path,
) -> None:
    in_python = getattr(_config(door, **{name: value}), name)
    from_flag = _settings(door, *flags)
    from_file = _settings(door, "--config", _toml(tmp_path, line, section))
    assert getattr(_config(door, **from_flag), name) == in_python
    assert getattr(_config(door, **from_file), name) == in_python


@pytest.mark.parametrize("door", DOORS)
def test_a_flag_beats_the_file(door: str, tmp_path: Path) -> None:
    path = _toml(tmp_path, "max_limit = 50", "policy")
    found = _settings(door, "--config", path, "--max-limit", "60")
    assert found["max_limit"] == 60


@pytest.mark.parametrize("door", DOORS)
def test_a_setting_nobody_gave_keeps_the_default_of_the_door(
    door: str,
) -> None:
    assert _settings(door) == {}


def test_max_affected_keeps_the_default_of_each_door() -> None:
    assert _config("mcp", **_settings("mcp")).max_affected == 100
    assert _config("admin", **_settings("admin")).max_affected == 1000


def test_every_operational_setting_is_a_field_of_the_config() -> None:
    fields = set(DoorSettings.model_fields)
    assert {setting.name for setting in OPERATIONAL} <= fields
    # what is left is the run mode, the ceiling mode, the rules table and allowed_hosts
    assert fields - {setting.name for setting in OPERATIONAL} == {
        "mode",
        "run",
        "collections",
        "allowed_hosts",
    }


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize(
    "name, flag",
    [
        ("default_limit", "--default-limit"),
        ("max_limit", "--max-limit"),
        ("max_time_ms", "--max-time-ms"),
        ("max_scan_docs", "--max-scan-docs"),
        ("max_affected", "--max-affected"),
        ("history_memory_entries", "--history-memory-entries"),
    ],
)
def test_a_wrong_number_stops_the_start_with_the_same_message_on_every_path(
    door: str, name: str, flag: str, tmp_path: Path
) -> None:
    common = ["--connection-string", server_dsn()]
    by_flag = CliRunner().invoke(cli, [door, *common, flag, "0"])
    by_file = CliRunner().invoke(
        cli,
        [
            door,
            *common,
            "--config",
            _toml(tmp_path, f"{name} = 0", "policy"),
        ],
    )
    assert by_flag.exit_code != 0
    assert by_file.exit_code != 0
    assert "greater than or equal to 1" in by_flag.output
    assert "greater than or equal to 1" in by_file.output
    assert name in by_flag.output
    assert name in by_file.output
    assert "Traceback" not in by_flag.output + by_file.output


@pytest.mark.parametrize("door", DOORS)
def test_a_wrong_history_span_is_refused_on_every_path(
    door: str, tmp_path: Path
) -> None:
    common = ["--connection-string", server_dsn()]
    by_flag = CliRunner().invoke(cli, [door, *common, "--history-ttl", "soon"])
    by_file = CliRunner().invoke(
        cli,
        [
            door,
            *common,
            "--config",
            _toml(tmp_path, 'history_ttl = "soon"', "policy"),
        ],
    )
    for result in (by_flag, by_file):
        assert result.exit_code != 0
        assert "not a valid duration" in result.output
        assert "Traceback" not in result.output


@pytest.mark.parametrize("door", DOORS)
def test_max_affected_is_a_key_of_the_policy_section(
    door: str, tmp_path: Path
) -> None:
    path = _toml(tmp_path, "max_affected = 'many'", "policy")
    result = CliRunner().invoke(
        cli, [door, "--connection-string", server_dsn(), "--config", path]
    )
    assert result.exit_code != 0
    assert "[policy] max_affected must be a number" in result.output


@pytest.mark.parametrize("door", DOORS)
def test_the_help_lists_every_operational_flag(door: str) -> None:
    result = CliRunner().invoke(cli, [door, "--help"])
    assert result.exit_code == 0
    for setting in OPERATIONAL:
        assert "--" + setting.name.replace("_", "-") in result.output


@pytest.mark.parametrize("page", ["mcp-server.md", "admin-config.md"])
def test_the_page_names_every_setting_and_says_it_has_a_flag(
    page: str,
) -> None:
    text = (REPOSITORY / "docs" / "batteries" / page).read_text("utf-8")
    for setting in OPERATIONAL:
        assert f"`{setting.name}`" in text
    assert "--max-limit" in text
    assert "flag" in text


def test_every_operational_setting_has_a_row_in_the_cases() -> None:
    assert {setting.name for setting in OPERATIONAL} == {
        case[0] for case in CASES
    }


def _values(door: str, *args: str) -> dict[str, Any]:
    """Every value the command line and the file gave, by option name."""
    ctx = COMMANDS[door].make_context(door, list(args))
    return {**ctx.params, **ctx.meta.get(META_KEY, {})}


def _sample(setting: Setting) -> tuple[Any, tuple[str, ...], str]:
    """A value of the setting, its flag words and its TOML text."""
    flag = "--" + setting.name.replace("_", "-")
    if setting.choices:
        word = setting.choices[0]
        return word, (flag, word), f'"{word}"'
    if setting.kind is bool:
        return True, (flag,), "true"
    if setting.kind is int:
        return 7, (flag, "7"), "7"
    if setting.kind is float:
        return 1.5, (flag, "1.5"), "1.5"
    if setting.kind is list:
        return ("a",), (flag, "a"), '["a"]'
    return "x", (flag, "x"), '"x"'


def _file(tmp_path: Path, setting: Setting, text: str) -> str:
    key = setting.key
    path = tmp_path / "beanie.toml"
    path.write_text(f"[{setting.section}]\n{key} = {text}\n", "utf-8")
    return str(path)


PANEL_IDS = [setting.name for setting in PANEL_SETTINGS]
SERVER_IDS = [setting.name for setting in SERVER_SETTINGS]


@pytest.mark.parametrize("setting", PANEL_SETTINGS, ids=PANEL_IDS)
def test_a_panel_setting_has_a_flag_and_a_key_with_the_same_value(
    setting: Setting, tmp_path: Path
) -> None:
    value, flags, text = _sample(setting)
    by_flag = _values("admin", *flags)
    by_file = _values("admin", "--config", _file(tmp_path, setting, text))
    assert by_flag[setting.name] == value
    assert by_file[setting.name] == value


@pytest.mark.parametrize("setting", PANEL_SETTINGS, ids=PANEL_IDS)
def test_a_panel_setting_is_not_an_option_of_the_mcp_server(
    setting: Setting,
) -> None:
    _, flags, _ = _sample(setting)
    result = CliRunner().invoke(cli, ["mcp", *flags])
    assert result.exit_code == 2
    assert "No such option" in result.output


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("setting", SERVER_SETTINGS, ids=SERVER_IDS)
def test_a_server_setting_is_in_the_server_section_and_a_flag(
    door: str, setting: Setting, tmp_path: Path
) -> None:
    value, flags, text = _sample(setting)
    by_flag = _values(door, *flags)
    by_file = _values(door, "--config", _file(tmp_path, setting, text))
    assert by_flag[setting.name] == value
    assert by_file[setting.name] == value


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize(
    "text, key",
    [
        ("host = 'listener'\n", "host"),
        ("port = 'any'\n", "port"),
        ("history = false\n", "history"),
        ("history_ttl = 'P30D'\n", "history_ttl"),
        ("service_collection = 'svc_data'\n", "service_collection"),
        ("[tls]\nproxy_headers = true\n", "[tls] proxy_headers"),
        ("[mcp]\nproxy_headers = true\n", "[mcp] proxy_headers"),
    ],
)
def test_the_old_places_of_a_key_are_gone(
    door: str, text: str, key: str, tmp_path: Path
) -> None:
    path = tmp_path / "beanie.toml"
    path.write_text(text, "utf-8")
    result = CliRunner().invoke(cli, [door, "--config", str(path)])
    assert result.exit_code == 1
    assert f"{key} is not a setting" in result.output
    assert "Traceback" not in result.output


def test_one_shared_beanie_toml_loads_for_both_admin_and_mcp(
    tmp_path: Path,
) -> None:
    from beanie._modes import Mode, NotebookMode
    from beanie._rights import Right
    from beanie.executors._admin_server import AdminSettings, _notebook_limits
    from beanie.executors._mcp_server import local_role_from_config
    from beanie.notebook._limits import NotebookLimits, bounds
    from beanie.platform.access._role import Collections
    from beanie.platform.mcp import McpConfig

    path = tmp_path / "beanie.toml"
    path.write_text(
        'run = "local"\n'
        'mode = "full"\n'
        'models = ["myapp.models"]\n'
        "\n"
        "[policy]\n"
        "max_limit = 75\n"
        'service_collection = "shared_svc"\n'
        "\n"
        "[server]\n"
        'host = "panel.internal"\n'
        "proxy_headers = true\n"
        'forwarded_allow_ips = "10.0.0.5"\n'
        "\n"
        "[collections.orders]\n"
        'history_ttl = "P30D"\n'
        "\n"
        "[admin]\n"
        'title = "Ops Panel"\n'
        'notebook = "off"\n'
        "assistant = true\n"
        "\n"
        "[admin.notebook_limits]\n"
        "max_cells = 40\n"
        "\n"
        "[tls]\n"
        'allow_hosts = ["admin.example.com"]\n'
        "insecure_cookies = true\n"
        "\n"
        "[mcp]\n"
        'transport = "http"\n'
        "\n"
        "[mcp.local]\n"
        'mode = "read-only"\n'
        'collections = "selected"\n'
        'select_names = ["orders"]\n'
        'rights = ["read"]\n',
        encoding="utf-8",
    )

    admin_vals = _values("admin", "--config", str(path))
    assert admin_vals["run_mode"] == "local"
    assert admin_vals["mode"] == "full"
    assert admin_vals["model_modules"] == ("myapp.models",)
    assert admin_vals["max_limit"] == 75
    assert admin_vals["service_collection"] == "shared_svc"
    assert admin_vals["host"] == "panel.internal"
    assert admin_vals["proxy_headers"] is True
    assert admin_vals["forwarded_allow_ips"] == "10.0.0.5"
    assert admin_vals["title"] == "Ops Panel"
    assert admin_vals["notebook"] == "off"
    assert admin_vals["assistant"] is True
    assert admin_vals["max_cells"] == 40
    assert admin_vals["allowed_hosts"] == ("admin.example.com",)
    assert admin_vals["insecure_cookies"] is True
    assert isinstance(admin_vals["collections"], Mapping)
    assert "orders" in admin_vals["collections"]
    assert admin_vals["collections"]["orders"].history_ttl == timedelta(
        days=30
    )
    for foreign in (
        "transport",
        "local_mode",
        "local_collections",
        "local_select_names",
        "local_select_prefixes",
        "local_exclude_names",
        "local_exclude_prefixes",
        "local_rights",
        "select_names",
    ):
        assert foreign not in admin_vals

    admin_ctx = admin_command.make_context("admin", ["--config", str(path)])
    admin_settings = AdminSettings.from_context(admin_ctx)
    admin_cfg = admin_settings.build_config(
        admin_ctx,
        mode=Mode(admin_ctx.params["mode"]),
        secure_cookies=not admin_settings.insecure_cookies,
        notebook_limits=_notebook_limits(admin_ctx, NotebookLimits, bounds),
    )
    assert admin_cfg.mode == Mode.FULL
    assert admin_cfg.title == "Ops Panel"
    assert admin_cfg.notebook == NotebookMode.OFF
    assert admin_cfg.assistant is True
    assert admin_cfg.notebook_limits.max_cells == 40
    assert admin_cfg.allowed_hosts == ("admin.example.com",)
    assert admin_cfg.secure_cookies is False
    assert admin_cfg.max_limit == 75
    assert admin_cfg.service_collection == "shared_svc"
    assert "orders" in admin_cfg.collections
    assert admin_cfg.collections["orders"].history_ttl == timedelta(days=30)

    mcp_vals = _values("mcp", "--config", str(path))
    assert mcp_vals["run_mode"] == "local"
    assert mcp_vals["model_modules"] == ("myapp.models",)
    assert mcp_vals["max_limit"] == 75
    assert mcp_vals["service_collection"] == "shared_svc"
    assert mcp_vals["host"] == "panel.internal"
    assert mcp_vals["proxy_headers"] is True
    assert mcp_vals["forwarded_allow_ips"] == "10.0.0.5"
    assert mcp_vals["transport"] == "http"
    assert mcp_vals["local_mode"] == "read-only"
    assert mcp_vals["local_collections"] == "selected"
    assert mcp_vals["local_select_names"] == ("orders",)
    assert mcp_vals["local_rights"] == ("read",)
    assert mcp_vals["allowed_hosts"] == ("admin.example.com",)
    assert isinstance(mcp_vals["collections"], Mapping)
    assert "orders" in mcp_vals["collections"]
    assert mcp_vals["collections"]["orders"].history_ttl == timedelta(days=30)
    for foreign in (
        "mode",
        "title",
        "notebook",
        "assistant",
        "insecure_cookies",
        "max_cells",
    ):
        assert foreign not in mcp_vals

    mcp_ctx = mcp_command.make_context("mcp", ["--config", str(path)])
    local_role = local_role_from_config(mcp_ctx)
    assert local_role.mode == Mode.READ_ONLY
    assert local_role.collections == Collections.SELECTED
    assert local_role.rights == frozenset({Right.READ})
    mcp_cfg = McpConfig(**shared_settings(mcp_ctx), local_role=local_role)
    assert mcp_cfg.max_limit == 75
    assert mcp_cfg.service_collection == "shared_svc"
    assert mcp_cfg.allowed_hosts == ("admin.example.com",)
    assert "orders" in mcp_cfg.collections
    assert mcp_cfg.collections["orders"].history_ttl == timedelta(days=30)
    assert mcp_cfg.local_role == local_role


def test_mcp_allowed_hosts_from_flag_and_toml_with_flag_precedence(
    tmp_path: Path,
) -> None:
    from pydantic import ValidationError

    from beanie.platform.admin import AdminConfig
    from beanie.platform.mcp import McpConfig

    assert AdminConfig().allowed_hosts is None
    assert AdminConfig().hosts() == ()
    assert McpConfig().allowed_hosts is None
    assert McpConfig().hosts() == ()

    raw_host: Any = "mcp.example.com"
    for config_cls in (AdminConfig, McpConfig):
        with pytest.raises(ValidationError) as bare_err:
            config_cls(allowed_hosts=raw_host)
        assert "tuple" in str(bare_err.value).lower()

        with pytest.raises(ValidationError) as empty_err:
            config_cls(allowed_hosts=("",))
        assert "at least 1 character" in str(empty_err.value)

        with pytest.raises(ValidationError) as blank_err:
            config_cls(allowed_hosts=("   ",))
        assert "host" in str(blank_err.value).lower()

    by_flag_ctx = mcp_command.make_context(
        "mcp",
        [
            "--allowed-hosts",
            "mcp.example.com",
            "--allowed-hosts",
            "127.0.0.1",
        ],
    )
    by_flag_cfg = McpConfig(**shared_settings(by_flag_ctx))
    assert by_flag_cfg.allowed_hosts == ("mcp.example.com", "127.0.0.1")
    assert by_flag_cfg.hosts() == ("mcp.example.com", "127.0.0.1")

    config_file = tmp_path / "mcp.toml"
    config_file.write_text(
        '[tls]\nallow_hosts = ["file.example.com"]\n', encoding="utf-8"
    )
    by_file_ctx = mcp_command.make_context(
        "mcp", ["--config", str(config_file)]
    )
    assert McpConfig(**shared_settings(by_file_ctx)).allowed_hosts == (
        "file.example.com",
    )

    both_ctx = mcp_command.make_context(
        "mcp",
        [
            "--config",
            str(config_file),
            "--allowed-hosts",
            "flag.example.com",
        ],
    )
    assert McpConfig(**shared_settings(both_ctx)).allowed_hosts == (
        "flag.example.com",
    )


def test_shared_config_top_level_mode_does_not_affect_mcp_local_role(
    tmp_path: Path,
) -> None:
    from beanie._modes import Mode
    from beanie.executors._mcp_server import local_role_from_config
    from beanie.platform.access._role import LOCAL_ROLE
    from beanie.platform.mcp import McpConfig

    path = tmp_path / "beanie.toml"
    path.write_text(
        'mode = "full"\n[policy]\nmax_limit = 50\n[admin]\ntitle = "Ops"\n',
        encoding="utf-8",
    )
    mcp_ctx = mcp_command.make_context("mcp", ["--config", str(path)])
    local_role = local_role_from_config(mcp_ctx)
    assert local_role == LOCAL_ROLE
    assert local_role.mode == Mode.READ_ONLY
    mcp_cfg = McpConfig(**shared_settings(mcp_ctx), local_role=local_role)
    assert mcp_cfg.max_limit == 50
    assert mcp_cfg.local_role == LOCAL_ROLE


def test_standalone_foreign_subsections_are_accepted(tmp_path: Path) -> None:
    admin_sub = tmp_path / "admin_sub.toml"
    admin_sub.write_text(
        "[admin.notebook_limits]\nmax_cells = 40\n",
        encoding="utf-8",
    )
    mcp_vals = _values("mcp", "--config", str(admin_sub))
    assert "max_cells" not in mcp_vals

    mcp_sub = tmp_path / "mcp_sub.toml"
    mcp_sub.write_text(
        '[mcp.local]\nmode = "read-only"\n',
        encoding="utf-8",
    )
    admin_vals = _values("admin", "--config", str(mcp_sub))
    assert "local_mode" not in admin_vals
    assert admin_vals["mode"] == "full"


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize(
    "text, expected",
    [
        ("[typo]\nx = 1\n", "[typo] is not a section"),
        ("bogus = 1\n", "bogus is not a setting"),
        ("admin = 'x'\n", "admin is not a setting"),
        ("mcp = 'x'\n", "mcp is not a setting"),
        ("tls = 'x'\n", "tls is not a setting"),
        ("[mode]\nx = 1\n", "[mode] is not a section"),
        ("[admin.typo]\nx = 1\n", "[admin] typo is not a setting"),
        ("[mcp.typo]\nx = 1\n", "[mcp] typo is not a setting"),
        (
            "[admin]\nnotebook_limits = 'x'\n",
            "[admin] notebook_limits is not a setting",
        ),
        ("[mcp]\nlocal = 'x'\n", "[mcp] local is not a setting"),
        ("mode = 123\n", "mode must be text"),
        ("mode = 'bogus'\n", "mode must be"),
        (
            f"uri = {urlunsplit(('mongodb', 'u:p@h', '/db', '', ''))!r}\n",
            "connection string",
        ),
        ("uri_env = 'MY_URI'\n", "connection options"),
        ("uri_file = '/tmp/uri'\n", "connection options"),
        (
            "[policy]\nmax_limit = 'high'\n",
            "[policy] max_limit must be a number",
        ),
        (
            "[mcp]\ntransport = 'http'\n[admin]\nnotebook = 'bogus'\n",
            "notebook must be off, local or container",
        ),
        (
            "[mcp]\ntransport = 'http'\n[admin]\nsecret = 'too-secret'\n",
            "secret does not belong in a file",
        ),
        (
            "mode = 'full'\n[admin]\ntitle = 'Ops'\n[tls]\ncert = 'c'\n"
            "[mcp]\ntransport = 'pipe'\n",
            "[mcp] transport must be",
        ),
        (
            "[admin]\ntitle = 'Ops'\n[mcp.local]\nrights = 123\n",
            "[mcp.local] rights must be a list of text",
        ),
    ],
)
def test_shared_config_still_refuses_unknown_forbidden_and_bad_types(
    door: str, text: str, expected: str, tmp_path: Path
) -> None:
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    result = CliRunner().invoke(cli, [door, "--config", str(path)])
    assert result.exit_code != 0
    assert expected in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("door", DOORS)
def test_the_help_lists_the_server_flags(door: str) -> None:
    result = CliRunner().invoke(cli, [door, "--help"])
    for flag in ("--proxy-headers", "--forwarded-allow-ips"):
        assert flag in result.output


def test_the_help_of_the_panel_lists_every_panel_flag() -> None:
    result = CliRunner().invoke(cli, ["admin", "--help"])
    for setting in PANEL_SETTINGS:
        assert "--" + setting.name.replace("_", "-") in result.output


@pytest.mark.parametrize("door", DOORS)
def test_history_memory_entries_default_precedence_and_validation(
    door: str, tmp_path: Path
) -> None:
    assert _config(door, **_settings(door)).history_memory_entries == 10_000
    path = _toml(tmp_path, "history_memory_entries = 500", "policy")
    found = _settings(
        door, "--config", path, "--history-memory-entries", "250"
    )
    assert found["history_memory_entries"] == 250

    bad_type = _toml(tmp_path, "history_memory_entries = 'many'", "policy")
    result = CliRunner().invoke(
        cli, [door, "--connection-string", server_dsn(), "--config", bad_type]
    )
    assert result.exit_code != 0
    assert "[policy] history_memory_entries must be a number" in result.output
    assert "Traceback" not in result.output


def test_admin_title_and_session_timeouts_are_declared_in_panel_settings() -> (
    None
):
    by_name = {setting.name: setting for setting in PANEL_SETTINGS}
    for name in ("title", "session_idle_timeout", "session_absolute_timeout"):
        assert name in by_name
        assert by_name[name].section == "admin"


def test_admin_title_wired_from_flag_and_toml_with_flag_precedence(
    tmp_path: Path,
) -> None:
    from beanie.executors._admin_server import AdminSettings

    by_flag_ctx = admin_command.make_context(
        "admin", ["--title", "Billing Admin"]
    )
    assert (
        AdminSettings.from_context(by_flag_ctx).build_config(by_flag_ctx).title
        == "Billing Admin"
    )

    path = _toml(tmp_path, 'title = "File Admin"', "admin")
    by_file_ctx = admin_command.make_context("admin", ["--config", path])
    assert (
        AdminSettings.from_context(by_file_ctx).build_config(by_file_ctx).title
        == "File Admin"
    )

    both_ctx = admin_command.make_context(
        "admin", ["--config", path, "--title", "Flag Admin"]
    )
    assert (
        AdminSettings.from_context(both_ctx).build_config(both_ctx).title
        == "Flag Admin"
    )

    empty_ctx = admin_command.make_context("admin", [])
    empty_cfg = AdminSettings.from_context(empty_ctx).build_config(empty_ctx)
    assert empty_cfg.title == "Beanie admin"
    assert empty_cfg.secure_cookies is True
    assert empty_cfg.allowed_hosts is None

    hosts_ctx = admin_command.make_context(
        "admin", ["--allowed-hosts", "admin.example.com"]
    )
    assert AdminSettings.from_context(hosts_ctx).build_config(
        hosts_ctx
    ).allowed_hosts == ("admin.example.com",)

    mcp_refused = CliRunner().invoke(cli, ["mcp", "--title", "Nope"])
    assert mcp_refused.exit_code == 2
    assert "No such option" in mcp_refused.output


def test_admin_session_timeouts_wired_from_flag_and_toml_with_flag_precedence(
    tmp_path: Path,
) -> None:
    from beanie.executors._admin_server import AdminSettings

    by_flag_ctx = admin_command.make_context(
        "admin",
        [
            "--session-idle-timeout",
            "PT15M",
            "--session-absolute-timeout",
            "PT4H",
        ],
    )
    by_flag = AdminSettings.from_context(by_flag_ctx).build_config(
        by_flag_ctx, run=RunMode.SERVER
    )
    assert by_flag.session.idle == timedelta(minutes=15)
    assert by_flag.session.absolute == timedelta(hours=4)

    path = _toml(
        tmp_path,
        'session_idle_timeout = "PT20M"\nsession_absolute_timeout = "PT6H"',
        "admin",
    )
    by_file_ctx = admin_command.make_context("admin", ["--config", path])
    by_file = AdminSettings.from_context(by_file_ctx).build_config(
        by_file_ctx, run=RunMode.SERVER
    )
    assert by_file.session.idle == timedelta(minutes=20)
    assert by_file.session.absolute == timedelta(hours=6)

    both_ctx = admin_command.make_context(
        "admin",
        [
            "--config",
            path,
            "--session-idle-timeout",
            "PT10M",
            "--session-absolute-timeout",
            "PT2H",
        ],
    )
    both = AdminSettings.from_context(both_ctx).build_config(
        both_ctx, run=RunMode.SERVER
    )
    assert both.session.idle == timedelta(minutes=10)
    assert both.session.absolute == timedelta(hours=2)

    idle_only_ctx = admin_command.make_context(
        "admin", ["--session-idle-timeout", "PT15M"]
    )
    idle_only = AdminSettings.from_context(idle_only_ctx).build_config(
        idle_only_ctx, run=RunMode.SERVER
    )
    assert idle_only.session.idle == timedelta(minutes=15)
    assert idle_only.session.absolute == timedelta(hours=10)

    absolute_only_ctx = admin_command.make_context(
        "admin", ["--session-absolute-timeout", "PT4H"]
    )
    absolute_only = AdminSettings.from_context(absolute_only_ctx).build_config(
        absolute_only_ctx, run=RunMode.SERVER
    )
    assert absolute_only.session.idle == timedelta(minutes=30)
    assert absolute_only.session.absolute == timedelta(hours=4)

    one_hour_ctx = admin_command.make_context(
        "admin", ["--session-absolute-timeout", "PT1H"]
    )
    one_hour = AdminSettings.from_context(one_hour_ctx).build_config(
        one_hour_ctx, run=RunMode.SERVER
    )
    assert one_hour.session.idle == timedelta(minutes=30)
    assert one_hour.session.absolute == timedelta(hours=1)

    mixed_path = _toml(tmp_path, 'session_idle_timeout = "PT15M"', "admin")
    mixed_ctx = admin_command.make_context(
        "admin",
        ["--config", mixed_path, "--session-absolute-timeout", "PT4H"],
    )
    mixed = AdminSettings.from_context(mixed_ctx).build_config(
        mixed_ctx, run=RunMode.SERVER
    )
    assert mixed.session.idle == timedelta(minutes=15)
    assert mixed.session.absolute == timedelta(hours=4)

    empty_ctx = admin_command.make_context("admin", [])
    empty = AdminSettings.from_context(empty_ctx).build_config(
        empty_ctx, run=RunMode.SERVER
    )
    assert empty.session.idle == timedelta(minutes=30)
    assert empty.session.absolute == timedelta(hours=10)

    for flag in ("--session-idle-timeout", "--session-absolute-timeout"):
        mcp_refused = CliRunner().invoke(cli, ["mcp", flag, "PT15M"])
        assert mcp_refused.exit_code == 2
        assert "No such option" in mcp_refused.output


@pytest.mark.parametrize(
    "args, toml_lines, expected",
    [
        (
            ("--session-idle-timeout", "soon"),
            'session_idle_timeout = "soon"',
            "ISO 8601",
        ),
        (
            ("--session-absolute-timeout", "soon"),
            'session_absolute_timeout = "soon"',
            "ISO 8601",
        ),
        (
            ("--session-idle-timeout", "PT0S"),
            'session_idle_timeout = "PT0S"',
            "greater than",
        ),
        (
            ("--session-absolute-timeout", "PT0S"),
            'session_absolute_timeout = "PT0S"',
            "greater than",
        ),
        (
            ("--session-absolute-timeout", "-PT5M"),
            'session_absolute_timeout = "-PT5M"',
            "greater than",
        ),
        (
            (
                "--session-idle-timeout",
                "PT12H",
                "--session-absolute-timeout",
                "PT4H",
            ),
            'session_idle_timeout = "PT12H"\nsession_absolute_timeout = "PT4H"',
            "exceed",
        ),
        (
            ("--session-idle-timeout", "PT13H"),
            'session_idle_timeout = "PT13H"',
            "exceed",
        ),
        (
            ("--session-absolute-timeout", "PT10M"),
            'session_absolute_timeout = "PT10M"',
            "exceed",
        ),
    ],
)
def test_admin_session_timeouts_reject_invalid_non_positive_and_idle_gt_absolute(
    args: tuple[str, ...], toml_lines: str, expected: str, tmp_path: Path
) -> None:
    common = ["--connection-string", server_dsn()]
    by_flag = CliRunner().invoke(cli, ["admin", *common, *args])
    by_file = CliRunner().invoke(
        cli,
        ["admin", *common, "--config", _toml(tmp_path, toml_lines, "admin")],
    )
    for result in (by_flag, by_file):
        assert result.exit_code != 0
        assert expected in result.output
        assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "words",
    [
        ("--session-idle-timeout", "PT15M"),
        ("--session-absolute-timeout", "PT20H"),
    ],
)
def test_a_local_run_has_no_sessions_and_refuses_a_session_span(
    words: tuple[str, ...], tmp_path: Path
) -> None:
    from beanie.executors._admin_server import AdminSettings

    path = _toml(
        tmp_path, f'{words[0][2:].replace("-", "_")} = "{words[1]}"', "admin"
    )
    for args in (words, ("--config", path)):
        ctx = admin_command.make_context("admin", list(args))
        with pytest.raises(click.ClickException) as raised:
            AdminSettings.from_context(ctx).build_config(ctx)
        assert "a local run has no sessions" in raised.value.message
        assert "--run server" in raised.value.message


def test_an_empty_title_is_refused() -> None:
    from beanie.executors._admin_server import AdminSettings

    ctx = admin_command.make_context("admin", ["--title", ""])
    with pytest.raises(ValidationError, match="title"):
        AdminSettings.from_context(ctx).build_config(ctx)


@pytest.mark.parametrize(
    "words",
    [
        ("--session-absolute-timeout", "PT15M"),
        ("--session-idle-timeout", "PT11H"),
    ],
)
def test_a_session_span_that_cannot_fit_the_effective_other_one_stops_the_start(
    words: tuple[str, ...],
) -> None:
    from beanie.exceptions import AdminSettingsError
    from beanie.executors._admin_server import AdminSettings

    ctx = admin_command.make_context("admin", list(words))
    with pytest.raises(click.ClickException) as raised:
        AdminSettings.from_context(ctx).build_config(ctx, run=RunMode.SERVER)
    assert isinstance(raised.value.__cause__, AdminSettingsError)
    message = raised.value.message
    assert "session_idle_timeout" in message
    assert "session_absolute_timeout" in message
    assert "--session-idle-timeout" in message


def test_equal_session_spans_are_accepted() -> None:
    from beanie.executors._admin_server import AdminSettings

    ctx = admin_command.make_context(
        "admin",
        [
            "--session-idle-timeout",
            "PT4H",
            "--session-absolute-timeout",
            "PT4H",
        ],
    )
    config = AdminSettings.from_context(ctx).build_config(
        ctx, run=RunMode.SERVER
    )
    assert config.session.idle == config.session.absolute == timedelta(hours=4)

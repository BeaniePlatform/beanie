"""Feature tests for `beanie admin` CLI options, config files, and validation."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

import click
import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.exceptions import AdminSettingsError, PolicySettingsError
from beanie.executors import _admin_server as admin_server
from beanie.executors import _mcp_server as mcp_server
from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    invoke_admin,
    write_admin_config,
)
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature


def _conf(tmp_path: Path, text: str) -> list[str]:
    return ["--config", write_admin_config(tmp_path, text)]


def test_help_lists_options_and_subcommands_and_omits_file_only_flags() -> (
    None
):
    result = invoke_admin("--help")
    assert result.exit_code == 0, result.output
    for kept in (
        "--mode",
        "--host",
        "--port",
        "--open",
        "--config",
        "--run",
        "--models",
        "user",
        "role",
        "token",
    ):
        assert kept in result.output
    assert re.search(r"--mode.*\[default: full\]", result.output, re.S)
    for panel in (
        "--secret-env",
        "--tls-cert",
        "--tls-key",
        "--proxy-headers",
        "--forwarded-allow-ips",
        "--insecure-cookies",
        "--mcp-url",
        "--notebook",
        "--assistant",
    ):
        assert panel in result.output
    for gone in ("--allow-host ",):
        assert gone not in result.output


def test_subcommand_goes_through_group_without_starting_panel() -> None:
    result = invoke_admin(
        "--connection-string", server_dsn(), "user", "--help"
    )
    assert result.exit_code == 0, result.output
    assert "Usage: cli admin user" in result.output
    assert "Beanie admin" not in result.output


def test_command_requires_connection_string(monkeypatch: Any) -> None:
    for name in ("BEANIE_URI", "BEANIE_MONGODB_URI", "MONGODB_URI"):
        monkeypatch.delenv(name, raising=False)
    result = invoke_admin()
    assert result.exit_code != 0
    assert "connection string" in result.output


def test_local_mode_refuses_non_loopback_address() -> None:
    result = invoke_admin(
        "--connection-string", server_dsn(), "--host", "0.0.0.0"
    )
    assert result.exit_code != 0
    assert "loopback" in result.output
    assert "--run server" in result.output


def test_server_mode_refuses_missing_or_short_secret(monkeypatch: Any) -> None:
    monkeypatch.delenv("BEANIE_SECRET", raising=False)
    monkeypatch.delenv("BEANIE_ADMIN_SECRET", raising=False)
    missing = invoke_admin(
        "--connection-string", server_dsn(), "--run", "server"
    )
    assert missing.exit_code != 0
    assert "BEANIE_SECRET" in missing.output

    short = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--run",
        "server",
        env={"BEANIE_SECRET": "short"},
    )
    assert short.exit_code != 0
    assert "32 characters" in short.output


def test_server_mode_ignores_old_secret_env_name_and_honors_custom_secret_env(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.delenv("BEANIE_SECRET", raising=False)
    monkeypatch.delenv("BEANIE_ADMIN_SECRET", raising=False)
    old_name = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--run",
        "server",
        env={"BEANIE_ADMIN_SECRET": SERVER_SECRET},
    )
    assert old_name.exit_code != 0
    assert "BEANIE_SECRET" in old_name.output

    custom = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--run",
        "server",
        *_conf(tmp_path, "[admin]\nsecret_env = 'MY_PANEL_SECRET'\n"),
    )
    assert custom.exit_code != 0
    assert "MY_PANEL_SECRET" in custom.output


def test_server_mode_refuses_plain_http_on_network_and_unpaired_tls_cert(
    tmp_path: Path,
) -> None:
    plain = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--run",
        "server",
        "--host",
        "0.0.0.0",
        env={"BEANIE_SECRET": SERVER_SECRET},
    )
    assert plain.exit_code != 0
    assert "plain HTTP" in plain.output

    cert = tmp_path / "cert.pem"
    cert.write_text("x", encoding="utf-8")
    unpaired = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--run",
        "server",
        *_conf(tmp_path, f"[tls]\ncert = {str(cert)!r}\n"),
        env={"BEANIE_SECRET": SERVER_SECRET},
    )
    assert unpaired.exit_code != 0
    assert "go together" in unpaired.output


def test_server_mode_without_users_refuses_with_hint() -> None:
    db_name = unique_database_name("admin_cli")
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        result = invoke_admin(
            "--connection-string",
            server_dsn(),
            "--database",
            db_name,
            "--run",
            "server",
            env={"BEANIE_SECRET": SERVER_SECRET},
        )
        assert result.exit_code != 0
        assert "there are no users yet" in result.output
        assert "beanie admin user create NAME --role admin" in result.output
    finally:
        client.drop_database(db_name)
        client.close()


def test_config_from_beanie_config_env_is_applied_and_old_env_is_ignored(
    tmp_path: Path,
) -> None:
    db_name = unique_database_name("admin_env")
    path = write_admin_config(
        tmp_path, "[policy]\nservice_collection = 'env_panel'\n"
    )
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        applied = invoke_admin(
            "--connection-string",
            server_dsn(),
            "--database",
            db_name,
            "user",
            "create",
            "ann",
            "--role",
            "admin",
            env={"BEANIE_CONFIG": path},
        )
        assert applied.exit_code == 0, applied.output
        assert "env_panel_users" in client[db_name].list_collection_names()

        ignored_db = unique_database_name("admin_old_env")
        try:
            ignored = invoke_admin(
                "--connection-string",
                server_dsn(),
                "--database",
                ignored_db,
                "user",
                "create",
                "bob",
                "--role",
                "admin",
                env={"BEANIE_ADMIN_CONFIG": path},
            )
            assert ignored.exit_code == 0, ignored.output
            assert (
                "env_panel_users"
                not in client[ignored_db].list_collection_names()
            )
        finally:
            client.drop_database(ignored_db)
    finally:
        client.drop_database(db_name)
        client.close()


def test_models_option_refuses_unimportable_or_empty_modules() -> None:
    missing = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--models",
        "no_such_module_here",
    )
    assert missing.exit_code != 0
    assert "could not import" in missing.output

    empty = invoke_admin(
        "--connection-string", server_dsn(), "--models", "json"
    )
    assert empty.exit_code != 0
    assert "no Beanie documents" in empty.output


def test_config_file_models_list_is_loaded(tmp_path: Path) -> None:
    result = invoke_admin(
        "--connection-string",
        server_dsn(),
        *_conf(tmp_path, "models = ['json']\n"),
    )
    assert result.exit_code != 0
    assert "no Beanie documents" in result.output


@pytest.mark.parametrize(
    "text, word",
    [
        ("notebok = true\n", "notebok"),
        ("[admin]\nnotebok = true\n", "[admin] notebok"),
        ("notebook = true\n", "notebook is not a setting; the settings are"),
        ("tls_cert = 'x'\n", "tls_cert is not a setting; the settings are"),
        (
            "allow_hosts = ['x']\n",
            "allow_hosts is not a setting; the settings are",
        ),
        ("[nothing]\nx = 1\n", "[nothing] is not a section"),
        (
            f"uri = {urlunsplit(('mongodb', 'u:p@h', '/db', '', ''))!r}\n",
            "connection string",
        ),
        ("secret = 'x'\n", "secret"),
        (
            "[admin]\nnotebook = 'yes'\n",
            "notebook must be off, local or container",
        ),
        ("[server]\nport = 'high'\n", "port must be a number"),
        ("models = 'one'\n", "models must be a list"),
        ("mode = 'root'\n", "mode must be"),
        ("run = 'cloud'\n", "run must be"),
        ("[admin]\nnotebook = [", "cannot read"),
        (
            "[policy]\nmax_limit = 'high'\n",
            "[policy] max_limit must be a number",
        ),
        (
            "[admin]\nanalysis_max_rows = 0\n",
            "analysis_max_rows must be 1 or more",
        ),
        (
            "[admin]\nanalysis_max_rows = -5\n",
            "analysis_max_rows must be 1 or more",
        ),
        ("[admin]\nassistant_auto_limit = 0\n", "assistant_auto_limit"),
        ("[admin]\nassistant_auto_limit = -3\n", "assistant_auto_limit"),
        ("[server]\nforwarded_allow_ips = '10.0.0.5'\n", "proxy_headers"),
        ("[policy]\nhistory_ttl = '1y'\n", "P365D"),
    ],
)
def test_bad_config_file_is_a_clean_error(
    tmp_path: Path, text: str, word: str
) -> None:
    result = invoke_admin(
        "--connection-string", server_dsn(), *_conf(tmp_path, text)
    )
    assert result.exit_code != 0
    assert word in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("url", ["mcp.example.com", "ftp://x/mcp", "https://"])
def test_bad_mcp_url_is_a_clean_error(tmp_path: Path, url: str) -> None:
    result = invoke_admin(
        "--connection-string",
        server_dsn(),
        *_conf(tmp_path, f"[admin]\nmcp_url = {url!r}\n"),
    )
    assert result.exit_code != 0
    assert "mcp_url" in result.output


@pytest.mark.parametrize(
    "table, words",
    [
        (
            "soft_delete = 'deleted_at'",
            "soft delete is a setting of the model",
        ),
        ("soft_delete = false", "Settings.use_soft_delete = True"),
        ("colour = 'red'", "colour is not a setting"),
        ("history_ttl = '1y'", "P365D"),
        ("history_ttl = 5", "must be text"),
    ],
)
def test_bad_collection_table_stops_start(
    tmp_path: Path, table: str, words: str
) -> None:
    result = invoke_admin(
        "--connection-string",
        server_dsn(),
        *_conf(tmp_path, f"[collections.orders]\n{table}\n"),
    )
    assert result.exit_code != 0
    assert words in result.output
    assert "[collections.orders]" in result.output
    assert "DocumentWithSoftDelete" not in result.output


def test_soft_delete_refusal_names_settings_attribute(tmp_path: Path) -> None:
    result = invoke_admin(
        "--connection-string",
        server_dsn(),
        *_conf(tmp_path, "[collections.orders]\nsoft_delete = 'deleted_at'\n"),
    )
    assert result.exit_code != 0
    assert "Settings.use_soft_delete = True" in result.output


def test_missing_config_file_is_a_clean_error(tmp_path: Path) -> None:
    result = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--config",
        str(tmp_path / "no.toml"),
    )
    assert result.exit_code != 0
    assert "no.toml" in result.output


def test_the_policy_config_spec_is_shared_with_mcp() -> None:
    assert (
        admin_server.CONFIG_SPEC.sections["policy"]
        == mcp_server.CONFIG_SPEC.sections["policy"]
    )


def test_shared_config_with_mcp_sections_is_accepted(tmp_path: Path) -> None:
    db_name = unique_database_name("admin_shared_cfg")
    path = write_admin_config(
        tmp_path,
        "[policy]\n"
        'service_collection = "shared_admin_svc"\n'
        "[admin]\n"
        'title = "Ops"\n'
        "[tls]\n"
        'allow_hosts = ["admin.example.com"]\n'
        "[mcp]\n"
        'transport = "http"\n'
        "[mcp.local]\n"
        'mode = "read-only"\n'
        'rights = ["read"]\n',
    )
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        result = invoke_admin(
            "--connection-string",
            server_dsn(),
            "--database",
            db_name,
            "--config",
            path,
            "user",
            "create",
            "ann",
            "--role",
            "admin",
        )
        assert result.exit_code == 0, result.output
        assert (
            "shared_admin_svc_users" in client[db_name].list_collection_names()
        )
    finally:
        client.drop_database(db_name)
        client.close()


def test_local_notebook_uses_panel_connection_and_never_runs_in_server_mode() -> (
    None
):
    login = urlunsplit(("mongodb", "nb:pw@x", "/db", "", ""))
    local = create_admin_app(AdminConfig(key=KEY), uri=server_dsn())
    assert local.state.admin.notebooks is not None
    with_login = create_admin_app(
        AdminConfig(key=KEY, notebook_uri=login), uri=server_dsn()
    )
    assert with_login.state.admin.notebooks is not None
    off = create_admin_app(
        AdminConfig(key=KEY, notebook=NotebookMode.OFF, notebook_uri=login),
        uri=server_dsn(),
    )
    assert off.state.admin.notebooks is None
    asked = create_admin_app(
        AdminConfig(key=KEY, notebook=NotebookMode.LOCAL), uri=server_dsn()
    )
    assert asked.state.admin.notebooks is not None
    server = create_admin_app(
        AdminConfig(run=RunMode.SERVER, secret=SERVER_SECRET), uri=server_dsn()
    )
    assert server.state.admin.notebooks is None
    with pytest.raises(AdminSettingsError, match="local run mode") as caught:
        create_admin_app(
            AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                secure_cookies=True,
                notebook=NotebookMode.LOCAL,
                notebook_uri=login,
            ),
            uri=server_dsn(),
        )
    assert 'notebook = "container"' in caught.value.beanie_hint


@pytest.mark.parametrize(
    "text, reason, hint_fragment",
    [
        (
            "[admin]\nanalysis_max_rows = 0\n",
            "must be 1 or more",
            "--analysis-max-rows",
        ),
        (
            "[admin]\nmax_waiting = 0\n",
            "must be 1 or more",
            "--max-waiting",
        ),
        (
            "[admin]\napproval_days = 0\n",
            "must be 1 or more",
            "--approval-days",
        ),
        (
            "[admin]\noutput_retention_days = 0\n",
            "must be 1 or more",
            "--output-retention-days",
        ),
        (
            "[admin]\napproval_rejected_days = 0\n",
            "must be 1 or more",
            "--approval-rejected-days",
        ),
        (
            "[admin]\nassistant_auto_limit = 0\n",
            "must be 1 or more",
            "--assistant-auto-limit",
        ),
        (
            "[server]\nforwarded_allow_ips = '10.0.0.5'\n",
            "only works together with proxy_headers",
            "--proxy-headers",
        ),
    ],
)
def test_admin_cli_setting_refusals_carry_actionable_hints(
    tmp_path: Path, text: str, reason: str, hint_fragment: str
) -> None:
    result = invoke_admin(
        "--connection-string", server_dsn(), *_conf(tmp_path, text)
    )
    assert result.exit_code != 0
    assert reason in result.output
    assert hint_fragment in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "field, filename",
    [
        ("cert", "cert.pem"),
        ("key", "key.pem"),
    ],
)
def test_unpaired_tls_cert_or_key_refusal_carries_actionable_hint(
    tmp_path: Path, field: str, filename: str
) -> None:
    pem = tmp_path / filename
    pem.write_text("x", encoding="utf-8")
    result = invoke_admin(
        "--connection-string",
        server_dsn(),
        "--run",
        "server",
        *_conf(tmp_path, f"[tls]\n{field} = {str(pem)!r}\n"),
        env={"BEANIE_SECRET": SERVER_SECRET},
    )
    assert result.exit_code != 0
    assert "go together" in result.output
    assert "--tls-cert" in result.output
    assert "--tls-key" in result.output
    assert "Traceback" not in result.output


def _write_cli_note_module(
    root: Path, name: str = "admin_cli_err_note_models"
) -> str:
    (root / f"{name}.py").write_text(
        "from beanie import Document\n\n\n"
        "class Note(Document):\n"
        "    title: str\n",
        encoding="utf-8",
    )
    return name


def test_admin_cli_preserves_beanie_error_hint_and_cause_for_app_and_policy_errors(
    tmp_path: Path, monkeypatch: Any
) -> None:
    mod = _write_cli_note_module(tmp_path)
    policy_conf = write_admin_config(
        tmp_path, "[policy]\ndefault_limit = 50\nmax_limit = 10\n"
    )
    policy_args = [
        "--root",
        str(tmp_path),
        "admin",
        "--connection-string",
        server_dsn(),
        "--models",
        mod,
        "--config",
        policy_conf,
    ]
    policy_result = CliRunner().invoke(cli, policy_args)
    assert policy_result.exit_code == 1, policy_result.output
    assert "Traceback" not in policy_result.output
    assert "default_limit cannot exceed max_limit" in policy_result.output
    assert "Lower default_limit or raise max_limit." in policy_result.output

    with pytest.raises(click.ClickException) as policy_exc:
        cli.main(policy_args, standalone_mode=False)
    assert isinstance(policy_exc.value.__cause__, PolicySettingsError)
    assert (
        "Lower default_limit or raise max_limit." in policy_exc.value.message
    )

    local_session_args = [
        "admin",
        "--connection-string",
        server_dsn(),
        "--session-idle-timeout",
        "PT15M",
    ]
    with pytest.raises(click.ClickException) as local_exc:
        cli.main(local_session_args, standalone_mode=False)
    assert "a local run has no sessions" in local_exc.value.message
    assert "--run server" in local_exc.value.message

    db_name = unique_database_name("admin_cli_hint")
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        created = invoke_admin(
            "--connection-string",
            server_dsn(),
            "--database",
            db_name,
            "user",
            "create",
            "ann",
            "--role",
            "admin",
        )
        assert created.exit_code == 0, created.output
        notebook_args = [
            "--root",
            str(tmp_path),
            "admin",
            "--connection-string",
            server_dsn(),
            "--database",
            db_name,
            "--models",
            mod,
            "--run",
            "server",
            "--notebook",
            "local",
        ]
        bad_notebook = CliRunner().invoke(
            cli, notebook_args, env={"BEANIE_SECRET": SERVER_SECRET}
        )
        assert bad_notebook.exit_code == 1, bad_notebook.output
        assert "Traceback" not in bad_notebook.output
        assert "local run mode" in bad_notebook.output
        assert 'notebook = "container"' in bad_notebook.output

        monkeypatch.setenv("BEANIE_SECRET", SERVER_SECRET)
        with pytest.raises(click.ClickException) as app_exc:
            cli.main(notebook_args, standalone_mode=False)
        assert isinstance(app_exc.value.__cause__, AdminSettingsError)
        assert "local run mode" in app_exc.value.message
        assert 'notebook = "container"' in app_exc.value.message
    finally:
        client.drop_database(db_name)
        client.close()

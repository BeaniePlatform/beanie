"""Contract tests for admin panel settings (contracts/product/admin-settings.md)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

import click
import pytest
from click.testing import CliRunner, Result
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import AdminSettingsError
from beanie.executors._admin_server import (
    CONFIG_SPEC,
    AdminSettings,
    admin_command,
)
from beanie.executors._config import (
    config_value,
    read_config,
    shared_settings,
)
from beanie.executors.cli import cli
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from tests.support.admin import (
    SERVER_SECRET,
    write_admin_config,
)
from tests.support.database import server_dsn, unique_database_name
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.contract


def _read_file(
    tmp_path: Path, text: str
) -> tuple[click.Context, AdminSettings]:
    """Parse a TOML file through the real Click config loader and AdminSettings.from_context."""
    path = write_admin_config(tmp_path, text, name="admin.toml")
    ctx = click.Context(admin_command)
    read_config(ctx, path, CONFIG_SPEC)
    return ctx, AdminSettings.from_context(ctx)


@pytest.fixture
def invoke_config(tmp_path: Path) -> Callable[[str], tuple[Result, str]]:
    """Run `beanie admin --config FILE` for configs that must fail before serving."""

    def run(text: str) -> tuple[Result, str]:
        path = write_admin_config(tmp_path, text, name="admin.toml")
        (tmp_path / "settings_models.py").write_text(
            "from beanie import Document\n\n\nclass Note(Document):\n    n: int = 0\n",
            encoding="utf-8",
        )
        result = CliRunner().invoke(
            cli,
            [
                "--root",
                str(tmp_path),
                "admin",
                "--models",
                "settings_models",
                "--connection-string",
                server_dsn(),
                "--database",
                unique_database_name("contract_settings"),
                "--config",
                path,
            ],
        )
        return result, result.output.replace(path, "FILE")

    return run


# --------------------------------------------------------------- the file, ok


def test_SET_OK_01_the_top_level_keys(tmp_path: Path) -> None:
    ctx, _ = _read_file(
        tmp_path, 'mode = "read-only"\n[policy]\nhistory = false'
    )
    assert ctx.default_map is not None
    assert ctx.default_map["mode"] == "read-only"
    assert shared_settings(ctx)["history"] is False


def test_SET_OK_02_host_and_port_go_to_the_server(tmp_path: Path) -> None:
    chosen = closed_port()
    ctx, _ = _read_file(
        tmp_path, f'[server]\nhost = "{LOCALHOST}"\nport = {chosen}'
    )
    assert ctx.default_map is not None
    assert ctx.default_map["host"] == LOCALHOST
    assert ctx.default_map["port"] == chosen


def test_SET_OK_03_the_journal_keeps_what_the_file_says(
    tmp_path: Path,
) -> None:
    ctx, _ = _read_file(
        tmp_path, '[policy]\nhistory_ttl = "P90D"\nhistory = false'
    )
    found = shared_settings(ctx)
    assert found["history"] is False
    assert found["history_ttl"] == dt.timedelta(days=90)


def test_SET_OK_04_a_file_without_history_leaves_the_default(
    tmp_path: Path,
) -> None:
    ctx, _ = _read_file(tmp_path, "")
    found = shared_settings(ctx)
    assert "history" not in found
    assert "history_ttl" not in found
    assert AdminConfig(**found).history_ttl == dt.timedelta(days=365)


def test_SET_OK_05_approvals_settings(tmp_path: Path) -> None:
    _, settings = _read_file(
        tmp_path,
        "[admin]\nmax_waiting = 20\napproval_days = 14\n"
        'approval_rejected_days = 7\napproval_default_role = "editor"',
    )
    assert settings.max_waiting == 20
    assert settings.approval_days == 14
    assert settings.approval_rejected_days == 7
    assert settings.approval_default_role == "editor"


def test_SET_OK_06_approvals_defaults(tmp_path: Path) -> None:
    _, settings = _read_file(tmp_path, "")
    assert settings.max_waiting is None
    assert settings.approval_days is None
    assert settings.approval_rejected_days == 30
    assert settings.approval_default_role == "viewer"


def test_SET_OK_07_the_assistant_and_the_analysis(tmp_path: Path) -> None:
    _, settings = _read_file(
        tmp_path,
        "[admin]\nassistant = false\nassistant_auto_limit = 5\n"
        'assistant_chat_ttl = "PT5M"\nanalysis_max_rows = 500',
    )
    assert settings.assistant is False
    assert settings.assistant_auto_limit == 5
    assert settings.assistant_chat_ttl == "PT5M"
    assert settings.analysis_max_rows == 500


def test_SET_OK_08_the_notebook_word(tmp_path: Path) -> None:
    _, settings = _read_file(tmp_path, '[admin]\nnotebook = "off"')
    assert settings.notebook is NotebookMode.OFF


def test_SET_OK_09_the_policy_section(tmp_path: Path) -> None:
    ctx, _ = _read_file(
        tmp_path,
        '[policy]\nexclude_names = ["payments"]\n'
        'exclude_prefixes = ["audit_"]\n'
        "max_limit = 100\ndefault_limit = 50",
    )
    assert tuple(config_value(ctx, "exclude_names", ())) == ("payments",)
    assert tuple(config_value(ctx, "exclude_prefixes", ())) == ("audit_",)
    assert config_value(ctx, "default_limit") == 50
    assert config_value(ctx, "max_limit") == 100


def test_SET_OK_11_a_table_for_a_collection(tmp_path: Path) -> None:
    ctx, _ = _read_file(tmp_path, '[collections.orders]\nhistory_ttl = "P30D"')
    collections = config_value(ctx, "collections", {})
    assert "orders" in collections
    assert collections["orders"].history_ttl == dt.timedelta(days=30)


def test_SET_OK_12_the_name_of_the_variable_of_the_secret(
    tmp_path: Path,
) -> None:
    _, settings = _read_file(tmp_path, '[admin]\nsecret_env = "MY_SECRET"')
    assert settings.secret_env == "MY_SECRET"


# -------------------------------------------------------------- the file, bad


@pytest.mark.parametrize(
    "text, words",
    [
        ('run = "embedded"', "run must be local or server"),
        ('mode = "write"', "mode must be read-only, no-delete or full"),
        ('[server]\nport = "80"', "port must be a number"),
        ("[server]\nhost = 5", "host must be text"),
        ('[policy]\nhistory = "yes"', "history must be true or false"),
        (
            '[policy]\nhistory_ttl = "soon"',
            "history_ttl 'soon' is not a valid duration.",
        ),
        ('models = "myapp.models"', "models must be a list of text"),
        ('[admin]\nassistant = "yes"', "[admin] assistant must be true or"),
        ("[admin]\nmax_waiting = 0", "[admin] max_waiting must be 1 or more"),
        (
            '[admin]\nmax_waiting = "ten"',
            "[admin] max_waiting must be a number",
        ),
        (
            "[admin]\napproval_days = 0",
            "[admin] approval_days must be 1 or more",
        ),
        (
            "[admin]\napproval_rejected_days = -5",
            "[admin] approval_rejected_days must be 1 or more",
        ),
        (
            "[admin]\nassistant_auto_limit = 0",
            "[admin] assistant_auto_limit must be 1 or more",
        ),
        (
            '[admin]\nassistant_chat_ttl = "soon"',
            "[admin] assistant_chat_ttl 'soon' is not an ISO 8601 duration",
        ),
        (
            '[admin]\nassistant_chat_ttl = "PT0S"',
            "[admin] 1 validation error for AdminConfig",
        ),
        (
            "[admin]\nanalysis_max_rows = -1",
            "[admin] analysis_max_rows must be 1 or more",
        ),
        (
            '[admin]\nnotebook_timeout = "x"',
            "[admin] notebook_timeout must be a number",
        ),
        (
            '[admin]\nmcp_url = "not a url"',
            "[admin] mcp_url must be an address like "
            "https://mcp.example.com/mcp",
        ),
        (
            '[tls]\nallow_hosts = "a.example"',
            "[tls] allow_hosts must be a list of text",
        ),
        ('[tls]\ncert = "x.pem"', "[tls] cert and key go together"),
    ],
)
def test_SET_NO_01_a_wrong_value_stops_the_start(
    invoke_config: Callable[[str], tuple[Result, str]],
    text: str,
    words: str,
) -> None:
    result, output = invoke_config(text)
    assert result.exit_code == 1
    assert words in output


@pytest.mark.parametrize(
    "text, words",
    [
        (
            'secret = "abc"',
            "secret: the secret does not belong in a file; keep it in the "
            "environment variable named by secret_env in [admin]",
        ),
        (
            f"uri = {urlunsplit(('mongodb', 'x', '', '', ''))!r}",
            "uri: the connection string does not belong in a file; use "
            "--connection-string-env or --connection-string-file on the command line",
        ),
        ("notebook = true", "notebook is not a setting; the settings are"),
        ("max_waiting = 5", "max_waiting is not a setting; the settings are"),
        (
            "[nosuch]\nx = 1",
            "[nosuch] is not a section; the sections are [admin], [mcp], "
            "[policy], [server], [tls]",
        ),
    ],
)
def test_SET_NO_02_a_key_that_does_not_belong_is_named(
    invoke_config: Callable[[str], tuple[Result, str]],
    text: str,
    words: str,
) -> None:
    result, output = invoke_config(text)
    assert result.exit_code == 1
    assert words in output


def test_SET_NO_03_an_unknown_key_lists_the_known_ones(
    invoke_config: Callable[[str], tuple[Result, str]],
) -> None:
    result, output = invoke_config("[admin]\nnosuch = 1")
    assert result.exit_code == 1
    assert "[admin] nosuch is not a setting; the settings are" in output
    assert "approval_default_role" in output


def test_SET_NO_04_a_port_out_of_range_is_a_usage_error(
    invoke_config: Callable[[str], tuple[Result, str]],
) -> None:
    too_high = 65536 + 4464
    result, output = invoke_config(f"[server]\nport = {too_high}")
    assert result.exit_code == 2
    assert (
        f"Invalid value for '--port': {too_high} is not in the range" in output
    )


def test_SET_NO_05_the_server_mode_needs_a_long_secret(
    invoke_config: Callable[[str], tuple[Result, str]],
) -> None:
    result, output = invoke_config('run = "server"')
    assert result.exit_code == 1
    assert "the server mode needs a secret of at least 32 characters" in output


def test_SET_NO_06_a_bad_notebook_word_is_named(
    invoke_config: Callable[[str], tuple[Result, str]],
) -> None:
    result, output = invoke_config('[admin]\nnotebook = "banana"')
    assert result.exit_code == 1
    assert "notebook must be off, local or container" in output


@pytest.mark.parametrize(
    "text, words",
    [
        (
            "[policy]\ndefault_limit = 500\nmax_limit = 100",
            "default_limit cannot exceed max_limit",
        ),
        (
            "[policy]\nmax_limit = 0",
            "max_limit\n  Input should be greater than or equal to 1",
        ),
        (
            "[policy]\ndefault_limit = -3",
            "default_limit\n  Input should be greater than or equal to 1",
        ),
        (
            "[policy]\nmax_time_ms = 0",
            "max_time_ms\n  Input should be greater than or equal to 1",
        ),
        (
            "[policy]\nmax_scan_docs = 0",
            "max_scan_docs\n  Input should be greater than or equal to 1",
        ),
    ],
)
def test_SET_NO_07_a_policy_value_is_refused_as_an_exception(
    invoke_config: Callable[[str], tuple[Result, str]],
    text: str,
    words: str,
) -> None:
    result, _ = invoke_config(text)
    assert result.exit_code == 1
    # a limit the model refuses is a refusal of the command (its text is the
    # output), any other refusal is the exception of the settings
    assert words in f"{result.output}{result.exception}"


def test_SET_NO_08_a_default_role_that_does_not_exist_is_not_checked(
    tmp_path: Path,
) -> None:
    _, settings = _read_file(
        tmp_path, '[admin]\napproval_default_role = "nosuch"'
    )
    assert settings.approval_default_role == "nosuch"


# --------------------------------------------------------- AdminConfig, direct


def test_SET_PY_OK_01_a_config_with_the_defaults() -> None:
    config = AdminConfig()
    assert config.run == "local"
    assert config.mode == "full"
    assert config.service_collection == "_beanie_admin"
    assert config.history_ttl == dt.timedelta(days=365)
    assert config.notebook_gateway == f"{LOCALHOST}:8401"
    assert config.notebook_timeout == pytest.approx(600.0)


def test_SET_PY_NO_01_a_wrong_run_is_refused() -> None:
    bad: Any = "cloud"
    with pytest.raises(ValidationError, match="run"):
        AdminConfig(run=bad)


@pytest.mark.parametrize("value", [0, -1, True, 2.5, "3"])
def test_SET_PY_NO_02_a_wrong_assistant_limit_is_refused(value: Any) -> None:
    with pytest.raises(ValidationError, match="assistant_auto_limit"):
        AdminConfig(assistant_auto_limit=value)


def test_SET_PY_NO_03_a_server_panel_needs_a_secret(
    scratch_db: AsyncDatabase[Any],
) -> None:
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(AdminConfig(run=RunMode.SERVER), database=scratch_db)
    assert "the server mode needs a secret" in str(caught.value)


def test_SET_PY_NO_04_an_embedded_panel_needs_auth_and_a_secret(
    scratch_db: AsyncDatabase[Any],
) -> None:
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED), database=scratch_db
        )
    assert "an embedded panel needs `auth` and a secret" in str(caught.value)


def test_SET_PY_NO_05_the_local_notebook_is_only_for_the_local_mode(
    scratch_db: AsyncDatabase[Any],
) -> None:
    config = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, notebook=NotebookMode.LOCAL
    )
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(config, database=scratch_db)
    assert "notebook = local runs the code of a cell as the user" in str(
        caught.value
    )


def test_SET_PY_NO_06_the_container_notebook_needs_its_tokens(
    scratch_db: AsyncDatabase[Any],
) -> None:
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        notebook=NotebookMode.CONTAINER,
    )
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(config, database=scratch_db)
    assert "the container notebook needs notebook_runner" in str(caught.value)


def test_SET_PY_NO_07_the_two_notebook_tokens_must_be_long_and_differ(
    scratch_db: AsyncDatabase[Any],
) -> None:
    short = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        notebook=NotebookMode.CONTAINER,
        notebook_runner=f"http://{LOCALHOST}:8400",
        notebook_runner_token="short",
        notebook_gateway_token="g" * 30,
    )
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(short, database=scratch_db)
    assert "notebook_runner_token is too short: use at least 24" in str(
        caught.value
    )
    same = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        notebook=NotebookMode.CONTAINER,
        notebook_runner=f"http://{LOCALHOST}:8400",
        notebook_runner_token="t" * 30,
        notebook_gateway_token="t" * 30,
    )
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(same, database=scratch_db)
    assert "must differ" in str(caught.value)

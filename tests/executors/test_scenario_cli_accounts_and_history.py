"""End-to-end scenario tests for CLI account management and history retention:
- CLI-09: Real `python -m beanie.executors.cli` subprocess lifecycle
  (`--help`, role/user/token create, list, revoke, delete).
- CLI-10: Full `beanie admin` and `beanie mcp` account lifecycle with presets,
  passwords via stdin, scoped tokens, and journal verification.
- CLI-11: `history retain --ttl 90d --yes --operator ops-bot` on both `admin`
  and `mcp` with empty OS user env, verifying `expires_at` and security audit."""

from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.scenario

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

HISTORY_STORE = "_beanie_admin"


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def _run_cli_subprocess(
    args: list[str], extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "beanie.executors.cli", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )


def test_real_cli_subprocess_help_and_account_lifecycle(
    sync_database: Database[Any],
):
    """CLI-09: real subprocess `beanie --help` and admin role/user/token lifecycle."""
    # 1. beanie --help lists all expected sections cleanly.
    helped = _run_cli_subprocess(["--help"])
    assert helped.returncode == 0, helped.stderr
    for section in ("Migrations", "Database", "Servers", "Auth", "Upgrade"):
        assert section in helped.stdout
    assert "Traceback" not in helped.stderr

    env = {"URI": _server_base_uri()}
    base = [
        "admin",
        "--connection-string-env",
        "URI",
        "--database",
        sync_database.name,
    ]

    # 2. role create
    r_create = _run_cli_subprocess(
        [
            *base,
            "role",
            "create",
            "support",
            "--mode",
            "read-only",
            "--collections",
            "selected",
            "--select-name",
            "orders",
        ],
        extra_env=env,
    )
    assert r_create.returncode == 0, r_create.stderr

    # 3. user create, token create, user list, token list, token revoke, user delete, role delete
    u_create = _run_cli_subprocess(
        [*base, "user", "create", "ann", "--role", "support"],
        extra_env=env,
    )
    assert u_create.returncode == 0, u_create.stderr

    t_create = _run_cli_subprocess(
        [
            *base,
            "token",
            "create",
            "ann",
            "--name",
            "laptop",
            "--expires",
            "30d",
        ],
        extra_env=env,
    )
    assert t_create.returncode == 0, t_create.stderr
    assert t_create.stdout.strip() != ""

    u_list = _run_cli_subprocess([*base, "user", "list"], extra_env=env)
    assert u_list.returncode == 0, u_list.stderr
    assert "ann" in u_list.stdout

    t_list = _run_cli_subprocess(
        [*base, "token", "list", "ann"], extra_env=env
    )
    assert t_list.returncode == 0, t_list.stderr
    assert "laptop" in t_list.stdout

    t_revoke = _run_cli_subprocess(
        [*base, "token", "revoke", "ann", "laptop"], extra_env=env
    )
    assert t_revoke.returncode == 0, t_revoke.stderr

    u_delete = _run_cli_subprocess(
        [*base, "user", "delete", "ann"], extra_env=env
    )
    assert u_delete.returncode == 0, u_delete.stderr

    r_delete = _run_cli_subprocess(
        [*base, "role", "delete", "support"], extra_env=env
    )
    assert r_delete.returncode == 0, r_delete.stderr

    # Verify DB reflects deletions.
    u_list_after = _run_cli_subprocess([*base, "user", "list"], extra_env=env)
    assert u_list_after.returncode == 0
    assert "ann" not in u_list_after.stdout
    r_list_after = _run_cli_subprocess([*base, "role", "list"], extra_env=env)
    assert r_list_after.returncode == 0
    assert "support" not in r_list_after.stdout


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_account_commands_with_password_scopes_and_journal(
    sync_database: Database[Any], product: str
):
    """CLI-10: presets, passwords via stdin, role change, scoped token, journal audit."""
    runner = CliRunner(env={"URI": _server_base_uri()})
    base = [
        product,
        "--connection-string-env",
        "URI",
        "--database",
        sync_database.name,
    ]

    # 1. role create --preset editor and custom support role
    r1 = runner.invoke(
        cli, [*base, "role", "create", "editor", "--preset", "editor"]
    )
    assert r1.exit_code == 0, r1.output
    r2 = runner.invoke(
        cli,
        [
            *base,
            "role",
            "create",
            "support",
            "--mode",
            "no-delete",
            "--collections",
            "selected",
            "--select-name",
            "orders",
            "--exclude-name",
            "orders_tmp",
        ],
    )
    assert r2.exit_code == 0, r2.output

    # 2. user create ann --role editor --password (via stdin)
    u1 = runner.invoke(
        cli,
        [*base, "user", "create", "ann", "--role", "editor", "--password"],
        input="StrongPass#2026\nStrongPass#2026\n",
    )
    assert u1.exit_code == 0, u1.output

    # 3. user role ann support
    ur = runner.invoke(cli, [*base, "user", "role", "ann", "support"])
    assert ur.exit_code == 0, ur.output

    # 4. user password ann (change password via stdin)
    up = runner.invoke(
        cli,
        [*base, "user", "password", "ann"],
        input="NewStrongPass#2026\nNewStrongPass#2026\n",
    )
    assert up.exit_code == 0, up.output

    # Check user list shows password
    ul = runner.invoke(cli, [*base, "user", "list"])
    assert ul.exit_code == 0, ul.output
    assert "ann" in ul.output
    assert "password" in ul.output.lower()

    # 5. token create with scopes and expiry
    tc = runner.invoke(
        cli,
        [
            *base,
            "token",
            "create",
            "ann",
            "--name",
            "cli",
            "--scope",
            "read-only",
            "--scope",
            "read",
            "--select-name",
            "orders",
            "--expires",
            "90d",
        ],
    )
    assert tc.exit_code == 0, tc.output
    # Extract the printed raw token secret (beanie_... or long opaque token line)
    tokens_found = re.findall(r"[A-Za-z0-9_-]{24,}", tc.output)
    assert tokens_found, f"expected token secret in output: {tc.output}"
    raw_secret = max(tokens_found, key=len)

    # 6. token list never prints raw secret and shows name/expiry
    tl = runner.invoke(cli, [*base, "token", "list", "ann"])
    assert tl.exit_code == 0, tl.output
    assert "cli" in tl.output
    assert raw_secret not in tl.output

    tr = runner.invoke(cli, [*base, "token", "revoke", "ann", "cli"])
    assert tr.exit_code == 0, tr.output

    ud = runner.invoke(cli, [*base, "user", "delete", "ann"])
    assert ud.exit_code == 0, ud.output

    rd = runner.invoke(cli, [*base, "role", "delete", "support"])
    assert rd.exit_code == 0, rd.output

    # Journal has recorded operator security audit entries in _beanie_admin
    audit_entries = list(
        sync_database[journal_collection(HISTORY_STORE)].find(
            {"security": True, "detail.by": "command line"}
        )
    )
    assert len(audit_entries) >= 5
    actions = {e["action"] for e in audit_entries}
    assert {
        "user_add",
        "user_roles",
        "user_password",
        "user_delete",
        "role_delete",
    } <= actions


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_history_retain_stamps_expiry_and_writes_security_audit(
    monkeypatch: Any,
    sync_database: Database[Any],
    product: str,
):
    """CLI-11: history retain --ttl 90d --yes --operator ops-bot with OS user env unset."""
    for var in ("LOGNAME", "USER", "LNAME", "USERNAME"):
        monkeypatch.delenv(var, raising=False)

    at = (dt.datetime.now(dt.UTC) - dt.timedelta(days=1)).replace(
        microsecond=0
    )
    inserted = sync_database[journal_collection(HISTORY_STORE)].insert_one(
        {"security": False, "action": "seed_entry", "at": at}
    )

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            product,
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "history",
            "retain",
            "--ttl",
            "90d",
            "--yes",
            "--operator",
            "ops-bot",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.output

    stamped = sync_database[journal_collection(HISTORY_STORE)].find_one(
        {"_id": inserted.inserted_id}
    )
    assert stamped is not None
    assert stamped.get("expires_at") is not None
    expected_expiry = at.replace(tzinfo=None) + dt.timedelta(days=90)
    actual_expiry = stamped["expires_at"].replace(tzinfo=None)
    assert actual_expiry == expected_expiry

    audit = sync_database[journal_collection(HISTORY_STORE)].find_one(
        {"security": True, "action": "history_retain"}
    )
    assert audit is not None
    assert audit["user"] == "ops-bot"

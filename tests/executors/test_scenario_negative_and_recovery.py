"""End-to-end scenario tests for CLI negative, error, and recovery journeys:
- CLI-33: Conflicting connection flag combinations exit 2 across commands.
- CLI-34: Over-permissive, empty, and missing --connection-string-file handling.
- CLI-36: Missing --models on beanie admin and beanie mcp exits 1 with hints.
- CLI-38: Account management refusals (duplicate role, role in use, last admin,
  notebook-direct without --notebook-login, empty/duplicate --role).
- CLI-39: Unreachable port, code 13 Unauthorized on service collection, missing
  database name, and unimportable --models module.
- CLI-42: history retain destructive non-TTY refusal, invalid TTL, blank operator."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import socket
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pytest
from click.testing import CliRunner
from pymongo import AsyncMongoClient
from pymongo.database import Database

from beanie.executors.cli import cli
from beanie.platform.access._journal import journal_collection
from tests.support.database import server_dsn, unique_database_name
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.scenario

DB_ENV_NAMES = ("BEANIE_DB", "BEANIE_DB_NAME", "BEANIE_DATABASE_NAME")
HISTORY_STORE = "_beanie_admin"


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def _uri_with_app_name(app_name: str) -> str:
    parts = urlsplit(server_dsn())
    query = dict(parse_qsl(parts.query))
    query["appName"] = app_name
    return urlunsplit(parts._replace(path="", query=urlencode(query)))


def _closed_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_minimal_models(folder: Path, prefix: str = "neg_mod") -> str:
    mod_name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    (folder / f"{mod_name}.py").write_text(
        "from beanie import Document\n\n"
        "class Order(Document):\n"
        "    code: str\n"
        "    class Settings:\n"
        '        name = "orders"\n',
        encoding="utf-8",
    )
    return mod_name


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: Any) -> None:
    for var in (*DB_ENV_NAMES, "BEANIE_URI", "BEANIE_CONFIG", "BEANIE_SECRET"):
        monkeypatch.delenv(var, raising=False)


def test_conflicting_connection_flags_exit_2_across_commands(tmp_path: Path):
    """CLI-33: All 4 conflicting connection flag combinations exit 2 with
    'only one' and no traceback across admin, mcp, inspect, notebook login-plan,
    and migrations run."""
    uri_file = tmp_path / "uri.txt"
    uri_file.write_text(_server_base_uri(), encoding="utf-8")
    os.chmod(uri_file, 0o600)

    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()

    dsn = _server_base_uri()
    combos = (
        ["--connection-string", dsn, "--connection-string-env", "MY_URI_VAR"],
        [
            "--connection-string",
            dsn,
            "--connection-string-file",
            str(uri_file),
        ],
        [
            "--connection-string-file",
            str(uri_file),
            "--connection-string-env",
            "MY_URI_VAR",
        ],
        [
            "--connection-string",
            dsn,
            "--connection-string-env",
            "MY_URI_VAR",
            "--connection-string-file",
            str(uri_file),
        ],
    )
    commands = (
        ["admin"],
        ["mcp"],
        ["inspect"],
        ["notebook", "login-plan", "--role", "support"],
        ["migrations", "run", "--out", str(mig_dir)],
    )
    runner = CliRunner(env={"MY_URI_VAR": dsn})
    for cmd in commands:
        for flags in combos:
            res = runner.invoke(cli, [*cmd, *flags])
            assert res.exit_code == 2, (
                f"{cmd} {flags}: exit={res.exit_code} out={res.output!r}"
            )
            assert "only one" in res.output.lower(), (
                f"{cmd} {flags}: {res.output!r}"
            )
            assert "--connection-string" in res.output
            assert "Traceback" not in res.output


def test_connection_string_file_permissions_empty_and_missing(tmp_path: Path):
    """CLI-34: Over-permissive (0644/0640/0666), empty (0600), and missing
    --connection-string-file are rejected cleanly without leaking the URI."""
    parts = urlsplit(server_dsn())
    secret_uri = urlunsplit(
        parts._replace(
            netloc=f"alice:s3cr3tpass@{parts.hostname}:{parts.port}",
            path=f"/{unique_database_name('uri_perm')}",
        )
    )
    runner = CliRunner()

    def _invoke_with_file(
        prefix: list[str], suffix: list[str], path: Path
    ) -> Any:
        return runner.invoke(
            cli, [*prefix, "--connection-string-file", str(path), *suffix]
        )

    command_shapes = (
        (["inspect"], []),
        (["admin"], ["user", "list"]),
        (["mcp"], ["user", "list"]),
    )

    # Over-permissive modes -> exit 1 with chmod 600 hint, no URI leaked.
    for mode in (0o644, 0o640, 0o666):
        uri_file = tmp_path / f"uri_{oct(mode)}.txt"
        uri_file.write_text(secret_uri, encoding="utf-8")
        os.chmod(uri_file, mode)
        for prefix, suffix in command_shapes:
            res = _invoke_with_file(prefix, suffix, uri_file)
            assert res.exit_code == 1, f"{prefix} {oct(mode)}: {res.output!r}"
            assert "chmod 600" in res.output
            assert "s3cr3tpass" not in res.output
            assert "Traceback" not in res.output

    # Empty 0600 file -> exit 1 with '<path> is empty'.
    empty_file = tmp_path / "empty_uri.txt"
    empty_file.write_text("   \n", encoding="utf-8")
    os.chmod(empty_file, 0o600)
    for prefix, suffix in command_shapes:
        res = _invoke_with_file(prefix, suffix, empty_file)
        assert res.exit_code == 1, f"{prefix} empty: {res.output!r}"
        assert "is empty" in res.output
        assert "Traceback" not in res.output

    # Non-existent file -> exit 2 (Click path check).
    missing_file = tmp_path / "does_not_exist.txt"
    for prefix, suffix in command_shapes:
        res = _invoke_with_file(prefix, suffix, missing_file)
        assert res.exit_code == 2, f"{prefix} missing: {res.output!r}"
        assert "Traceback" not in res.output


def test_missing_models_option_refused_with_generate_hints():
    """CLI-36: beanie admin and beanie mcp without --models exit 1 cleanly
    naming both `beanie generate models` and `beanie generate app`."""
    runner = CliRunner()
    for door in ("admin", "mcp"):
        res = runner.invoke(
            cli, [door, "--connection-string", _server_base_uri()]
        )
        assert res.exit_code == 1, f"{door}: {res.output!r}"
        assert "--models" in res.output
        assert "beanie generate models" in res.output
        assert "beanie generate app" in res.output
        assert "Traceback" not in res.output


def test_account_management_refusals_preserve_db_state(
    sync_database: Database[Any],
):
    """CLI-38: Duplicate role, deleting in-use role, removing/demoting last
    admin, notebook-direct without --notebook-login, and empty/duplicate --role
    all fail cleanly with hints and leave DB unchanged."""
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    base = [
        "admin",
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        sync_database.name,
    ]

    # Seed: root (active admin with password), custom role support, ann (support).
    assert (
        runner.invoke(
            cli,
            [*base, "user", "create", "root", "--role", "admin", "--password"],
            input="S3cur3Admin!\nS3cur3Admin!\n",
            catch_exceptions=False,
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli,
            [*base, "role", "create", "support", "--mode", "read-only"],
            catch_exceptions=False,
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli,
            [*base, "user", "create", "ann", "--role", "support"],
            catch_exceptions=False,
        ).exit_code
        == 0
    )

    # 1. Duplicate role without --replace -> exit 1 hinting --replace.
    dup_role = runner.invoke(
        cli, [*base, "role", "create", "support", "--mode", "read-only"]
    )
    assert dup_role.exit_code == 1, dup_role.output
    assert "--replace" in dup_role.output
    assert "Traceback" not in dup_role.output

    # 2. Delete role still assigned to ann -> exit 1, role remains in DB.
    in_use = runner.invoke(cli, [*base, "role", "delete", "support"])
    assert in_use.exit_code == 1, in_use.output
    assert "ann" in in_use.output or "use" in in_use.output.lower()
    assert "Traceback" not in in_use.output
    assert (
        sync_database["_beanie_admin_roles"].find_one({"name": "support"})
        is not None
    )

    # 3. Delete or demote last administrator root -> exit 1, root stays admin.
    del_root = runner.invoke(cli, [*base, "user", "delete", "root"])
    assert del_root.exit_code == 1, del_root.output
    assert "last administrator" in del_root.output.lower()
    assert "Traceback" not in del_root.output

    demote_root = runner.invoke(
        cli, [*base, "user", "role", "root", "support"]
    )
    assert demote_root.exit_code == 1, demote_root.output
    assert "last administrator" in demote_root.output.lower()
    assert "Traceback" not in demote_root.output
    users_after = runner.invoke(
        cli, [*base, "user", "list"], catch_exceptions=False
    )
    assert "root" in users_after.output
    assert "admin" in users_after.output

    # 4. notebook-direct right without --notebook-login -> exit 1/2 with hint.
    nb_role = runner.invoke(
        cli,
        [
            *base,
            "role",
            "create",
            "nb",
            "--mode",
            "read-only",
            "--right",
            "$tools:notebook-direct",
        ],
    )
    assert nb_role.exit_code in (1, 2), nb_role.output
    assert "--notebook-login" in nb_role.output
    assert "Traceback" not in nb_role.output

    # 5. Empty --role "" and duplicate --role support --role support -> exit 1/2.
    empty_role = runner.invoke(
        cli, [*base, "user", "create", "bob", "--role", ""]
    )
    assert empty_role.exit_code in (1, 2), empty_role.output
    assert "Traceback" not in empty_role.output

    dup_user_role = runner.invoke(
        cli,
        [
            *base,
            "user",
            "create",
            "bob",
            "--role",
            "support",
            "--role",
            "support",
        ],
    )
    assert dup_user_role.exit_code in (1, 2), dup_user_role.output
    assert "Traceback" not in dup_user_role.output
    assert (
        sync_database["_beanie_admin_users"].find_one(
            {"identifiers.value": "bob"}
        )
        is None
    )


async def test_connection_auth_missing_db_and_bad_models_errors(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-39: Unreachable port, code 13 Unauthorized on service collection,
    missing DB name, and unimportable --models all exit 1 with clean Error:
    lines and hints and zero tracebacks."""
    mod_name = _write_minimal_models(tmp_path, "cli39_mod")
    closed_port = _closed_local_port()
    dead_parts = urlsplit(server_dsn())
    dead_uri = urlunsplit(
        (
            dead_parts.scheme,
            f"{dead_parts.hostname}:{closed_port}",
            f"/{unique_database_name('dead')}",
            "",
            "",
        )
    )
    runner = CliRunner()

    def _invoke(cmd: list[str], cwd: Path | None = None) -> Any:
        if cwd is not None:
            with contextlib.chdir(cwd):
                return runner.invoke(cli, cmd)
        return runner.invoke(cli, cmd)

    # 1. Unreachable closed local port (--connect-timeout-ms 200).
    for cmd in (
        [
            "inspect",
            "--connection-string",
            dead_uri,
            "--connect-timeout-ms",
            "200",
        ],
        [
            "diff",
            "--connection-string",
            dead_uri,
            "--models",
            mod_name,
            "--connect-timeout-ms",
            "200",
        ],
        [
            "admin",
            "--connection-string",
            dead_uri,
            "--connect-timeout-ms",
            "200",
            "user",
            "list",
        ],
        [
            "admin",
            "--connection-string",
            dead_uri,
            "--connect-timeout-ms",
            "200",
            "role",
            "create",
            "r1",
            "--mode",
            "read-only",
        ],
    ):
        res = await asyncio.to_thread(_invoke, cmd, tmp_path)
        assert res.exit_code == 1, f"dead port {cmd}: {res.output!r}"
        assert "Error:" in res.output
        assert "Traceback" not in res.output

    # 2. Missing DB name (URI without path DB and no --database / BEANIE_DB).
    no_db_uri = _server_base_uri()
    for cmd in (
        ["inspect", "--connection-string", no_db_uri],
        ["diff", "--connection-string", no_db_uri, "--models", mod_name],
        ["admin", "--connection-string", no_db_uri, "user", "list"],
        [
            "admin",
            "--connection-string",
            no_db_uri,
            "role",
            "create",
            "r1",
            "--mode",
            "read-only",
        ],
    ):
        res = await asyncio.to_thread(_invoke, cmd, tmp_path)
        assert res.exit_code == 1, f"no db {cmd}: {res.output!r}"
        assert "Error:" in res.output
        assert (
            "--database" in res.output
            or "BEANIE_DB" in res.output
            or "no database" in res.output.lower()
        )
        assert "Traceback" not in res.output

    # 3. Unimportable --models nonexistent.mod.
    for cmd in (
        [
            "diff",
            "--connection-string",
            _server_base_uri(),
            "--database",
            sync_database.name,
            "--models",
            "nonexistent.mod",
        ],
        [
            "admin",
            "--connection-string",
            _server_base_uri(),
            "--database",
            sync_database.name,
            "--models",
            "nonexistent.mod",
        ],
    ):
        res = await asyncio.to_thread(_invoke, cmd)
        assert res.exit_code == 1, f"bad mod {cmd}: {res.output!r}"
        assert "Error:" in res.output
        assert "nonexistent.mod" in res.output
        assert "--root" in res.output or "PYTHONPATH" in res.output
        assert "Traceback" not in res.output

    # 4. Server code 13 (Unauthorized) on service collection write.
    app_name = unique_app_name()
    fp_client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=app_name
    )
    try:
        async with failpoint(
            fp_client,
            data={
                "failCommands": ["insert", "createIndexes"],
                "errorCode": 13,
                "errmsg": "not authorized on service collection",
            },
        ):
            unauth_uri = _uri_with_app_name(app_name)
            res = await asyncio.to_thread(
                runner.invoke,
                cli,
                [
                    "admin",
                    "--connection-string",
                    unauth_uri,
                    "--database",
                    sync_database.name,
                    "role",
                    "create",
                    "blocked_role",
                    "--mode",
                    "read-only",
                ],
            )
            assert res.exit_code == 1, res.output
            assert "Error:" in res.output
            assert "Traceback" not in res.output
            assert (
                "service" in res.output.lower()
                or "read" in res.output.lower()
                or "permission" in res.output.lower()
                or "authorized" in res.output.lower()
            )
    finally:
        await fp_client.close()


def test_history_retain_non_tty_refusal_bad_ttl_and_blank_operator(
    sync_database: Database[Any],
):
    """CLI-42: history retain refuses destructive expiry without TTY/--yes,
    rejects invalid TTL, and rejects blank --operator."""
    old_at = (dt.datetime.now(dt.UTC) - dt.timedelta(days=10)).replace(
        microsecond=0
    )
    inserted = sync_database[journal_collection(HISTORY_STORE)].insert_one(
        {"security": False, "action": "old_entry", "at": old_at}
    )

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    base = [
        "admin",
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        sync_database.name,
        "history",
        "retain",
    ]

    # 1. Non-TTY destructive expiry without --yes -> refused, doc untouched.
    no_yes = runner.invoke(cli, [*base, "--ttl", "P1D"])
    assert no_yes.exit_code == 1, no_yes.output
    assert "Traceback" not in no_yes.output
    doc = sync_database[journal_collection(HISTORY_STORE)].find_one(
        {"_id": inserted.inserted_id}
    )
    assert doc is not None
    assert doc.get("expires_at") is None

    # 2. Invalid TTL -> exit 1 with clean format error.
    bad_ttl = runner.invoke(
        cli, [*base, "--ttl", "not-a-duration", "--yes", "--operator", "ops"]
    )
    assert bad_ttl.exit_code == 1, bad_ttl.output
    assert "Error:" in bad_ttl.output
    assert "not-a-duration" in bad_ttl.output
    assert "Traceback" not in bad_ttl.output

    # 3. Blank --operator "   " -> exit 1 with exact operator error.
    blank_op = runner.invoke(
        cli, [*base, "--ttl", "P90D", "--yes", "--operator", "   "]
    )
    assert blank_op.exit_code == 1, blank_op.output
    assert (
        "operator name cannot be empty; give --operator NAME"
        in blank_op.output
    )
    assert "Traceback" not in blank_op.output

"""End-to-end scenario tests for CLI executor edge & scale corners:
- CLI-52: Atomic 0600 overwrite for `auth keys new --out --force`, read-only
  directory refusal for `inspect --out` leaving no temp files, and pre-flight
  refusal for partially populated `generate app` directory.
- CLI-53: Hidden deprecated aliases `migrate` and `new-migration` emit
  deprecation warnings on stderr and execute real migrations cleanly.
- CLI-60: `role create --replace` preserves user assignment, invalid `--expires`
  values exit 1 with format hints, and concurrent `user create` succeeds for
  exactly one caller without corrupting the users collection."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import ObjectId
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def test_atomic_key_mode_readonly_dir_and_partial_app_dir_preflight(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-52: auth keys new --force replaces 0644 with 0600; inspect into
    read-only dir exits 1 with no temp files; generate app into partial dir
    fails pre-flight leaving models.py and app.py unwritten."""
    sync_database["orders"].insert_one({"_id": ObjectId(), "code": "A1"})
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    conn = [
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        sync_database.name,
    ]

    # 1. Existing 0644 jwt.pem replaced atomically with mode 0600.
    key_path = tmp_path / "jwt.pem"
    key_path.write_text("old-key-content\n", encoding="utf-8")
    os.chmod(key_path, 0o644)
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o644

    key_res = runner.invoke(
        cli,
        ["auth", "keys", "new", "--out", str(key_path), "--force"],
        catch_exceptions=False,
    )
    assert key_res.exit_code == 0, key_res.output
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    assert "BEGIN PRIVATE KEY" in key_path.read_text(encoding="utf-8")

    # 2. Read-only parent dir -> inspect exits 1 cleanly, no temp files left.
    ro_dir = tmp_path / "ro_dir"
    ro_dir.mkdir()
    os.chmod(ro_dir, 0o555)
    try:
        ro_res = runner.invoke(
            cli, ["inspect", *conn, "--out", str(ro_dir / "schema.json")]
        )
        assert ro_res.exit_code == 1, ro_res.output
        assert "Traceback" not in ro_res.output
        assert list(ro_dir.iterdir()) == []
    finally:
        os.chmod(ro_dir, 0o755)

    # 3. Partial app dir with only admin.py -> pre-flight refuses without --force
    #    and writes neither models.py nor app.py.
    partial_dir = tmp_path / "partial_app"
    partial_dir.mkdir()
    sentinel = "# keep my admin\n"
    (partial_dir / "admin.py").write_text(sentinel, encoding="utf-8")

    gen_res = runner.invoke(
        cli, ["generate", "app", *conn, "--all", "--out", str(partial_dir)]
    )
    assert gen_res.exit_code == 1, gen_res.output
    assert "--force" in gen_res.output
    assert "Traceback" not in gen_res.output
    assert (partial_dir / "admin.py").read_text(encoding="utf-8") == sentinel
    assert not (partial_dir / "models.py").exists()
    assert not (partial_dir / "app.py").exists()


def test_hidden_deprecated_migration_aliases_warn_and_execute(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-53: `migrate` and `new-migration` are hidden from `beanie --help`,
    print deprecation warnings on stderr naming the new commands, and run."""
    runner = CliRunner()

    # 1. Hidden from top-level --help.
    help_res = runner.invoke(cli, ["--help"], catch_exceptions=False)
    assert help_res.exit_code == 0, help_res.output
    assert "new-migration" not in help_res.stdout
    assert "\n  migrate " not in help_res.stdout

    # 2. new-migration warns and creates migration file.
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    new_res = runner.invoke(
        cli,
        ["new-migration", "--name", "init", "--out", str(mig_dir)],
        catch_exceptions=False,
    )
    assert new_res.exit_code == 0, new_res.output
    assert "beanie migrations new" in new_res.stderr
    assert len(list(mig_dir.glob("*init*.py"))) == 1

    # 3. migrate warns and runs migrations cleanly against real MongoDB.
    run_res = runner.invoke(
        cli,
        [
            "migrate",
            "--connection-string",
            server_dsn(),
            "--database",
            sync_database.name,
            "--out",
            str(mig_dir),
        ],
        catch_exceptions=False,
    )
    assert run_res.exit_code == 0, run_res.output
    assert "beanie migrations run" in run_res.stderr


def test_role_replace_invalid_expires_and_concurrent_user_create(
    sync_database: Database[Any],
):
    """CLI-60: role create --replace updates role in place keeping user
    assignment; invalid --expires exits 1 cleanly; concurrent user create
    succeeds for exactly one caller."""
    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    base = [
        "admin",
        "--connection-string-env",
        "SHOP_URI",
        "--database",
        sync_database.name,
    ]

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

    # 1. role create --replace updates support in place without breaking ann.
    replaced = runner.invoke(
        cli,
        [
            *base,
            "role",
            "create",
            "support",
            "--mode",
            "no-delete",
            "--replace",
        ],
        catch_exceptions=False,
    )
    assert replaced.exit_code == 0, replaced.output
    role_doc = sync_database["_beanie_admin_roles"].find_one(
        {"name": "support"}
    )
    assert role_doc is not None
    assert role_doc["mode"] == "no-delete"
    user_list = runner.invoke(
        cli, [*base, "user", "list"], catch_exceptions=False
    )
    assert "ann" in user_list.output
    assert "support" in user_list.output

    # 2. Invalid --expires values (past date, negative, unparseable) exit 1 cleanly.
    for bad_exp in ("2020-01-01", "-5d", "not-a-date"):
        res = runner.invoke(
            cli,
            [
                *base,
                "token",
                "create",
                "ann",
                "--name",
                "bad",
                "--expires",
                bad_exp,
            ],
        )
        assert res.exit_code == 1, f"--expires {bad_exp}: {res.output!r}"
        assert "Traceback" not in res.output
        assert "Error:" in res.output

    # 3. Concurrent user create (real subprocesses) -> exactly 1 succeeds, 1 fails cleanly.
    def _create_race_user() -> tuple[int, str]:
        env = environment_without_coverage()
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
        )
        env["SHOP_URI"] = _server_base_uri()
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "beanie.executors.cli",
                *base,
                "user",
                "create",
                "race_user",
                "--role",
                "support",
            ],
            cwd=REPOSITORY,
            env=env,
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_create_race_user)
        f2 = pool.submit(_create_race_user)
        results = [f1.result(), f2.result()]

    codes = sorted(code for code, _ in results)
    assert codes == [0, 1], f"expected [0, 1], got {results}"
    failed_out = next(out for code, out in results if code == 1)
    assert "Traceback" not in failed_out
    assert "race_user" in failed_out or "already" in failed_out.lower()
    users_list = runner.invoke(
        cli, [*base, "user", "list"], catch_exceptions=False
    )
    assert users_list.output.count("race_user") == 1

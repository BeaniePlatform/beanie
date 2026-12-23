"""End-to-end scenario tests for sensitive report, auth keys, and compat upgrade:
- CLI-12: `beanie sensitive` (table/json/csv), `beanie auth keys new --out` (0600),
  `beanie compat check` (table/json), `beanie compat upgrade` (dry-run & write).
- CLI-57: Full v2-to-v3 compat upgrade lifecycle: `compat check` (exit 1) ->
  `compat upgrade --create` -> `migrations run` -> `compat check` (exit 0)
  verifying user fields preserved and `_revision_id`/`_deleted_at` renamed."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from bson import Binary, ObjectId
from click.testing import CliRunner
from pymongo.database import Database

from beanie.auth.keys import SigningKey
from beanie.executors.cli import cli
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.scenario


def _server_base_uri() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="", fragment=""))


def test_sensitive_auth_keys_and_compat_commands(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-12: sensitive (table/json/csv), auth keys new (0600), compat check & upgrade."""
    sync_database["notes_v2"].insert_one(
        {
            "_id": ObjectId(),
            "title": "Legacy Note",
            "secret": "hidden-value",
            "revision_id": Binary.from_uuid(uuid.uuid4()),
            "deleted_at": None,
        }
    )

    mod_name = f"compat_models_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{mod_name}.py").write_text(
        "from beanie import Document\n"
        "from beanie.fields import Sensitive\n\n"
        "class LegacyNote(Document):\n"
        "    title: str\n"
        "    secret: Sensitive[str]\n"
        "    class Settings:\n"
        '        name = "notes_v2"\n'
        "        use_revision = True\n"
        "        use_soft_delete = True\n",
        encoding="utf-8",
    )

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})

    with contextlib.chdir(tmp_path):
        # 1. beanie sensitive in table, json, csv (no DB connection required).
        for fmt in ("table", "json", "csv"):
            res = runner.invoke(
                cli,
                ["sensitive", "--models", mod_name, "--format", fmt],
                catch_exceptions=False,
            )
            assert res.exit_code == 0, res.output
            assert "secret" in res.stdout
            assert "hidden-value" not in res.stdout
            if fmt == "json":
                parsed = json.loads(res.stdout)
                assert any(r["field"] == "secret" for r in parsed)

        # 2. beanie auth keys new --alg ES256 --kid 2026-12 --out <dir>/jwt.pem
        key_path = tmp_path / "jwt.pem"
        key_res = runner.invoke(
            cli,
            [
                "auth",
                "keys",
                "new",
                "--alg",
                "ES256",
                "--kid",
                "2026-12",
                "--out",
                str(key_path),
            ],
            catch_exceptions=False,
        )
        assert key_res.exit_code == 0, key_res.output
        assert key_path.is_file()
        mode = stat.S_IMODE(os.stat(key_path).st_mode)
        assert mode == 0o600
        assert "BEGIN PRIVATE KEY" in key_path.read_text(encoding="utf-8")
        assert "kid: 2026-12" in key_res.stderr
        assert "alg: ES256" in key_res.stderr

        # 3. beanie compat check (table and json) -> exits 1 reporting old v2 rows.
        check_table = runner.invoke(
            cli,
            [
                "compat",
                "check",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--models",
                mod_name,
            ],
            catch_exceptions=False,
        )
        assert check_table.exit_code == 1
        assert "revision_id" in check_table.stdout
        assert "deleted_at" in check_table.stdout
        assert "compatible: false" in check_table.stdout

        check_json = runner.invoke(
            cli,
            [
                "compat",
                "check",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--format",
                "json",
            ],
            catch_exceptions=False,
        )
        assert check_json.exit_code == 1
        payload = json.loads(check_json.stdout)
        assert payload["compatible"] is False
        assert "notes_v2" in payload["collections"]

        # 4. beanie compat upgrade --dry-run then real write.
        mig_dir = tmp_path / "mig"
        dry = runner.invoke(
            cli,
            [
                "compat",
                "upgrade",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--out",
                str(mig_dir),
                "--create",
                "--dry-run",
            ],
            catch_exceptions=False,
        )
        assert dry.exit_code == 0, dry.output
        assert "would rename" in dry.stdout
        assert not mig_dir.exists()

        real = runner.invoke(
            cli,
            [
                "compat",
                "upgrade",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--out",
                str(mig_dir),
                "--create",
            ],
            catch_exceptions=False,
        )
        assert real.exit_code == 0, real.output
        py_files = list(mig_dir.glob("*.py"))
        assert len(py_files) == 1
        assert "wrote " in real.stdout


def test_compat_upgrade_and_migrations_run_end_to_end(
    sync_database: Database[Any], tmp_path: Path
):
    """CLI-57: compat check (1) -> compat upgrade -> migrations run -> compat check (0)."""
    rev_id = Binary.from_uuid(uuid.uuid4())
    del_at = dt.datetime(2026, 5, 1, 12, 0, tzinfo=dt.UTC)
    sync_database["articles"].insert_many(
        [
            {
                "_id": ObjectId(),
                "title": "First",
                "views": 100,
                "revision_id": rev_id,
                "deleted_at": None,
            },
            {
                "_id": ObjectId(),
                "title": "Archived",
                "views": 42,
                "revision_id": Binary.from_uuid(uuid.uuid4()),
                "deleted_at": del_at,
            },
        ]
    )

    mod_name = f"articles_compat_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{mod_name}.py").write_text(
        "from beanie import Document\n\n"
        "class Article(Document):\n"
        "    title: str\n"
        "    views: int\n"
        "    class Settings:\n"
        '        name = "articles"\n'
        "        use_revision = True\n"
        "        use_soft_delete = True\n",
        encoding="utf-8",
    )

    runner = CliRunner(env={"SHOP_URI": _server_base_uri()})
    mig_dir = tmp_path / "migrations"

    with contextlib.chdir(tmp_path):
        # 1. compat check -> exits 1
        before = runner.invoke(
            cli,
            [
                "compat",
                "check",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--models",
                mod_name,
            ],
            catch_exceptions=False,
        )
        assert before.exit_code == 1
        assert "revision_id" in before.stdout
        assert "deleted_at" in before.stdout

        # 2. compat upgrade --create -> writes migration file
        upgraded = runner.invoke(
            cli,
            [
                "compat",
                "upgrade",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--models",
                mod_name,
                "--out",
                str(mig_dir),
                "--create",
            ],
            catch_exceptions=False,
        )
        assert upgraded.exit_code == 0, upgraded.output
        assert len(list(mig_dir.glob("*.py"))) == 1

        # 3. migrations run -> executes rename migration
        migrated = runner.invoke(
            cli,
            [
                "migrations",
                "run",
                "--connection-string",
                server_dsn(),
                "--database",
                sync_database.name,
                "--out",
                str(mig_dir),
            ],
            catch_exceptions=False,
        )
        assert migrated.exit_code == 0, migrated.output

        # 4. compat check -> exits 0 (compatible: true) and DB docs renamed cleanly
        after = runner.invoke(
            cli,
            [
                "compat",
                "check",
                "--connection-string-env",
                "SHOP_URI",
                "--database",
                sync_database.name,
                "--models",
                mod_name,
            ],
            catch_exceptions=False,
        )
        assert after.exit_code == 0, after.output
        assert "compatible: true" in after.stdout

    docs = {d["title"]: d for d in sync_database["articles"].find()}
    assert set(docs) == {"First", "Archived"}
    assert docs["First"]["views"] == 100
    assert docs["Archived"]["views"] == 42
    for doc in docs.values():
        assert "revision_id" not in doc
        assert "deleted_at" not in doc
        assert "_revision_id" in doc
        assert "_deleted_at" in doc


def _run_auth_keys_new(*args: str) -> subprocess.CompletedProcess[str]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "beanie.executors.cli",
            "auth",
            "keys",
            "new",
            *args,
        ],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )


def test_auth_keys_new_stdout_algorithms_and_validation():
    """CLI-58: auth keys new writes pure PEM to stdout and metadata only to
    stderr, supports ES256/RS256/Ed25519, accepts a 64-char --kid boundary,
    and rejects invalid --alg, empty, >64-char, and invalid-character --kid
    with explicit error text and hint and no traceback."""
    # 1. Default invocation: pure PEM on stdout, kid/alg only on stderr.
    default_run = _run_auth_keys_new()
    assert default_run.returncode == 0, default_run.stderr
    assert "BEGIN PRIVATE KEY" in default_run.stdout
    assert "kid:" not in default_run.stdout
    assert "alg:" not in default_run.stdout
    assert "kid:" in default_run.stderr
    assert "alg: ES256" in default_run.stderr
    kid_line = next(
        line
        for line in default_run.stderr.splitlines()
        if line.startswith("kid: ")
    )
    default_kid = kid_line.removeprefix("kid: ").strip()
    loaded = SigningKey.from_pem(default_run.stdout, kid=default_kid)
    assert loaded.kid == default_kid
    assert loaded.alg == "ES256"

    # 2. All 3 supported algorithms with explicit --kid + 64-char boundary.
    for alg in ("ES256", "RS256", "Ed25519"):
        kid = f"key-{alg.lower()}"
        res = _run_auth_keys_new("--alg", alg, "--kid", kid)
        assert res.returncode == 0, res.stderr
        assert "BEGIN PRIVATE KEY" in res.stdout
        assert f"kid: {kid}" in res.stderr
        assert f"alg: {alg}" in res.stderr
        parsed = SigningKey.from_pem(res.stdout, kid=kid)
        assert parsed.kid == kid
        assert parsed.alg == alg

    max_kid = "k" * 64
    max_res = _run_auth_keys_new("--kid", max_kid)
    assert max_res.returncode == 0, max_res.stderr
    assert "BEGIN PRIVATE KEY" in max_res.stdout
    assert f"kid: {max_kid}" in max_res.stderr
    assert SigningKey.from_pem(max_res.stdout, kid=max_kid).kid == max_kid

    # 3. Invalid --alg -> exit 2, no traceback.
    bad_alg = _run_auth_keys_new("--alg", "HS256")
    assert bad_alg.returncode == 2
    assert "Traceback" not in bad_alg.stderr
    assert "HS256" in bad_alg.stderr
    assert "ES256" in bad_alg.stderr

    # 4. Empty, >64-char, and invalid-character --kid -> exit 1 with exact
    # kid rule error and hint, no PEM emitted, no traceback.
    for bad_kid in ("", "k" * 65, "bad/kid", "bad kid"):
        res = _run_auth_keys_new("--kid", bad_kid)
        assert res.returncode == 1, (
            f"expected exit 1 for --kid={bad_kid!r}, got {res.returncode}; "
            f"stderr={res.stderr!r}"
        )
        assert res.stdout == ""
        assert "Error:" in res.stderr
        assert "1 to 64 characters" in res.stderr
        assert repr(bad_kid) in res.stderr
        assert "Use a kid containing only letters, digits" in res.stderr
        assert "Traceback" not in res.stderr

    # 5. In-process CliRunner check for empty --kid exercises error + hint directly.
    in_proc = CliRunner().invoke(cli, ["auth", "keys", "new", "--kid", ""])
    assert in_proc.exit_code == 1, in_proc.output
    assert in_proc.stdout == ""
    assert "Error:" in in_proc.stderr
    assert "1 to 64 characters" in in_proc.stderr
    assert "Use a kid containing only letters, digits" in in_proc.stderr
    assert "Traceback" not in in_proc.stderr

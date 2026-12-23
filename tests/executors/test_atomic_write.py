"""Feature tests for atomic `--out` writes (mode preservation and cleanup on OS
errors) and UTC timestamps for new migration files."""

import os
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.feature

ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0
POSIX_USER = pytest.mark.skipif(
    sys.platform == "win32" or ROOT_USER, reason="file modes are POSIX"
)


def _inspect_out(target: Path, *, force: bool = False) -> Any:
    args = [
        "inspect",
        "--connection-string",
        server_dsn(),
        "--database",
        unique_database_name("atomic"),
        "--out",
        str(target),
    ]
    if force:
        args.append("--force")
    return CliRunner().invoke(cli, args)


def test_a_write_keeps_the_mode_of_an_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "schema.json"
    target.write_text("# old\n", encoding="utf-8")
    if sys.platform != "win32":
        target.chmod(0o640)

    result = _inspect_out(target, force=True)
    assert result.exit_code == 0, result.output
    assert target.read_text(encoding="utf-8") != "# old\n"
    if sys.platform != "win32":
        assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_a_new_file_gets_the_ordinary_mode(tmp_path: Path) -> None:
    target = tmp_path / "new_schema.json"

    result = _inspect_out(target)
    assert result.exit_code == 0, result.output
    assert target.is_file()
    if sys.platform != "win32":
        assert stat.S_IMODE(target.stat().st_mode) & 0o600 == 0o600


def test_a_failed_write_under_a_regular_file_leaves_no_temp_files(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "out_area"
    out_dir.mkdir()
    blocker = out_dir / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    target = blocker / "schema.json"

    result = _inspect_out(target, force=True)
    assert result.exit_code == 1
    assert "cannot write" in result.output
    assert "Traceback" not in result.output
    assert [item.name for item in out_dir.iterdir()] == ["not_a_dir"]


@POSIX_USER
def test_a_failed_write_in_a_readonly_folder_leaves_the_old_file_whole(
    tmp_path: Path,
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    target = locked / "existing.json"
    target.write_text("# old\n", encoding="utf-8")
    locked.chmod(0o500)
    try:
        result = _inspect_out(target, force=True)
    finally:
        locked.chmod(0o700)
    assert result.exit_code == 1
    assert "cannot write" in result.output
    assert "Traceback" not in result.output
    assert target.read_text(encoding="utf-8") == "# old\n"
    assert [item.name for item in locked.iterdir()] == ["existing.json"]


def test_a_migration_name_starts_with_the_utc_time(tmp_path: Path) -> None:
    env = environment_without_coverage()
    env["TZ"] = "Pacific/Auckland"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    before = datetime.now(UTC).strftime("%Y%m%d%H%M")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "beanie.executors.cli",
            "migrations",
            "new",
            "-n",
            "utc_stamp",
            "--out",
            str(tmp_path),
        ],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    after = datetime.now(UTC).strftime("%Y%m%d%H%M")
    assert done.returncode == 0, done.stderr
    created = list(tmp_path.glob("*_utc_stamp.py"))
    assert len(created) == 1
    assert created[0].name[:12] in {before, after}

"""Unit tests for unreadable migration folders: clean exit 1 message with hint,
not a PermissionError traceback."""

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.unit

ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0
POSIX_USER = pytest.mark.skipif(
    sys.platform == "win32" or ROOT_USER, reason="file modes are POSIX"
)


@pytest.fixture
def closed_folder(tmp_path: Path) -> Iterator[Path]:
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "20260101000000_a.py").write_text("", encoding="utf-8")
    folder.chmod(0)
    try:
        yield folder
    finally:
        folder.chmod(0o700)


@POSIX_USER
def test_migrations_run_with_a_folder_that_cannot_be_read(
    closed_folder: Path,
) -> None:
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("folder_read"),
            "--out",
            str(closed_folder),
        ],
    )
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert not isinstance(result.exception, PermissionError)
    assert "Traceback" not in result.output
    assert str(closed_folder) in result.output
    assert "right to read" in result.output


@POSIX_USER
def test_a_folder_that_can_be_listed_but_not_searched_is_a_message(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "20260101000000_a.py").write_text("", encoding="utf-8")
    folder.chmod(0o444)
    try:
        result = CliRunner().invoke(
            cli,
            [
                "migrations",
                "run",
                "--connection-string",
                server_dsn(),
                "--database",
                unique_database_name("folder_read"),
                "--out",
                str(folder),
            ],
        )
    finally:
        folder.chmod(0o700)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert not isinstance(result.exception, PermissionError)
    assert "Traceback" not in result.output
    assert "right to read" in result.output

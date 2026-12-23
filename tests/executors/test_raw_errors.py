"""Feature tests ensuring user-named files that cannot be read or written and
broken pyproject.toml files produce clean CLI error messages (no tracebacks)."""

import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python_json,
)

pytestmark = pytest.mark.feature

ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0
POSIX_USER = pytest.mark.skipif(
    sys.platform == "win32" or ROOT_USER, reason="file modes are POSIX"
)


def _assert_clean_failure(result: Any) -> None:
    assert result.exit_code != 0
    assert not isinstance(result.exception, (OSError, UnicodeDecodeError))
    assert "Traceback" not in result.output
    assert isinstance(result.exception, SystemExit)


def _invoke(*args: str, env: dict[str, str] | None = None) -> Any:
    return CliRunner(env={"BEANIE_URI": server_dsn(), **(env or {})}).invoke(
        cli, list(args)
    )


def _child_env() -> dict[str, str]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    return env


def test_generate_from_a_schema_file_that_is_not_text_is_a_message(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bin.json"
    path.write_bytes(b"\xff\xfe\x00")
    result = _invoke(
        "generate", "models", "--all", "--stdout", "--schema", str(path)
    )
    _assert_clean_failure(result)
    assert "UTF-8" in result.output
    assert "bin.json" in result.output


@POSIX_USER
def test_a_schema_file_without_the_right_to_read_it_is_a_message(
    tmp_path: Path,
) -> None:
    path = tmp_path / "locked.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0)
    try:
        result = _invoke(
            "generate", "models", "--all", "--stdout", "--schema", str(path)
        )
    finally:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    _assert_clean_failure(result)
    assert "locked.json" in result.output


def test_diff_from_a_schema_file_that_is_not_text_is_a_message(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bin.json"
    path.write_bytes(b"\xff\xfe\x00")
    models = tmp_path / "sample_diff_models.py"
    models.write_text(
        "from beanie import Document\n\n\nclass Note(Document):\n    count: int\n",
        encoding="utf-8",
    )
    env = _child_env()
    env["BEANIE_URI"] = server_dsn()
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "beanie.executors.cli",
            "--root",
            str(tmp_path),
            "diff",
            "--models",
            "sample_diff_models",
            "--schema",
            str(path),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    assert done.returncode != 0
    assert "Traceback" not in done.stderr
    assert "bin.json" in done.stderr


def test_inspect_out_in_a_folder_that_does_not_exist_is_a_message(
    tmp_path: Path,
) -> None:
    result = _invoke(
        "inspect",
        "--database",
        unique_database_name("raw_inspect"),
        "--out",
        str(tmp_path / "nofolder" / "a.json"),
    )
    _assert_clean_failure(result)
    assert "a.json" in result.output


def _real_schema(tmp_path: Path) -> Path:
    schema = tmp_path / "schema.json"
    made = _invoke(
        "inspect",
        "--database",
        unique_database_name("raw_schema"),
        "--out",
        str(schema),
    )
    assert made.exit_code == 0, made.output
    return schema


def test_generate_out_that_is_a_folder_is_a_message(tmp_path: Path) -> None:
    schema = _real_schema(tmp_path)
    target = tmp_path / "dir.py"
    target.mkdir()
    result = _invoke(
        "generate",
        "models",
        "--all",
        "--schema",
        str(schema),
        "--out",
        str(target),
    )
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert not isinstance(result.exception, OSError)
    assert "Traceback" not in result.output
    assert "is a directory" in result.output
    assert str(target) in result.output


def test_generate_out_under_a_file_is_a_message(tmp_path: Path) -> None:
    schema = _real_schema(tmp_path)
    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="utf-8")
    target = blocker / "n.py"
    result = _invoke(
        "generate",
        "models",
        "--all",
        "--schema",
        str(schema),
        "--out",
        str(target),
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert not isinstance(result.exception, OSError)
    assert "Traceback" not in result.output
    assert "cannot make the folder" in result.output
    assert str(blocker) in result.output


def test_a_connection_string_file_that_is_not_text_is_a_message(
    tmp_path: Path,
) -> None:
    path = tmp_path / "uri.txt"
    path.write_bytes(b"\xff\xfe\x00")
    path.chmod(0o600)
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string-file",
            str(path),
            "--database",
            unique_database_name("raw_uri"),
            "--out",
            str(tmp_path),
        ],
    )
    _assert_clean_failure(result)
    assert "uri.txt" in result.output


def test_a_broken_pyproject_is_a_message_of_the_migrations_settings(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.beanie", encoding="utf-8")
    result = run_python_json(
        """
import json
from beanie.exceptions import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings.get_from_toml("connection_string")
except MigrationSettingsError as error:
    print(json.dumps({"message": str(error), "hint": error.beanie_hint}))
else:
    raise AssertionError("MigrationSettingsError was not raised")
""",
        cwd=tmp_path,
        env=_child_env(),
        isolated=False,
    )
    assert "pyproject.toml" in result["message"]
    assert result["hint"]


def test_a_pyproject_that_is_not_utf8_is_a_message_of_the_settings(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_bytes(b"\xff\xfe\x00")
    result = run_python_json(
        """
import json
from beanie.exceptions import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings.get_from_toml("connection_string")
except MigrationSettingsError as error:
    print(json.dumps({"message": str(error), "hint": error.beanie_hint}))
else:
    raise AssertionError("MigrationSettingsError was not raised")
""",
        cwd=tmp_path,
        env=_child_env(),
        isolated=False,
    )
    assert "pyproject.toml" in result["message"]
    assert result["hint"]


def test_the_migrate_command_with_a_broken_pyproject_is_a_message(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.beanie", encoding="utf-8")
    env = _child_env()
    for name in ("BEANIE_URI", "BEANIE_DB", "BEANIE_PATH"):
        env.pop(name, None)
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "beanie.executors.cli",
            "migrations",
            "run",
            "--database",
            unique_database_name("raw_toml"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    assert done.returncode != 0
    assert "Traceback" not in done.stderr
    assert "pyproject.toml" in done.stderr


@POSIX_USER
def test_a_new_migration_in_a_folder_that_refuses_is_a_message(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "migrations"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        result = CliRunner().invoke(
            cli,
            ["migrations", "new", "-n", "sample", "--out", str(folder)],
        )
    finally:
        folder.chmod(0o700)
    _assert_clean_failure(result)
    assert str(folder) in result.output


def test_a_new_migration_under_a_file_is_a_message(tmp_path: Path) -> None:
    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="utf-8")
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "new",
            "-n",
            "sample",
            "--out",
            str(blocker / "mig"),
            "--create",
        ],
    )
    _assert_clean_failure(result)
    assert "afile" in result.output


def test_a_token_file_and_a_login_file_that_are_not_text_are_messages(
    tmp_path: Path,
) -> None:
    pytest.importorskip("fastapi")
    binary = tmp_path / "secret"
    binary.write_bytes(b"\xff\xfe\x00")
    if sys.platform != "win32":
        binary.chmod(0o600)
    token_result = CliRunner().invoke(
        cli,
        [
            "notebook-runner",
            "--token-file",
            str(binary),
            "--image",
            "ok/image",
            "--allow-tag",
            "--check",
        ],
    )
    _assert_clean_failure(token_result)
    assert str(binary) in token_result.output

    good_token = tmp_path / "good_token"
    good_token.write_text("t" * 40 + "\n", encoding="utf-8")
    if sys.platform != "win32":
        good_token.chmod(0o600)
    login_result = CliRunner().invoke(
        cli,
        [
            "notebook-runner",
            "--token-file",
            str(good_token),
            "--login-file",
            str(binary),
            "--image",
            "ok/image",
            "--allow-tag",
            "--check",
        ],
    )
    _assert_clean_failure(login_result)
    assert str(binary) in login_result.output

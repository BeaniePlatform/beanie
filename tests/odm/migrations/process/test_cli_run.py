"""E2E CLI tests for `beanie migrations run` against a real MongoDB server."""

import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import MongoClient
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import (
    DSN_VARIABLE,
    REQUIRE_REPLICA_SET_VARIABLE,
    is_replica_set_reply,
    server_dsn,
    unique_database_name,
)
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.requirements import unmet

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

ENV_NAMES = (
    "BEANIE_URI",
    "BEANIE_CONNECTION_URI",
    "BEANIE_CONNECTION_STRING",
    "BEANIE_MONGODB_DSN",
    "BEANIE_MONGODB_URI",
    "BEANIE_DB",
    "BEANIE_DB_NAME",
    "BEANIE_DATABASE_NAME",
    "BEANIE_PATH",
    "BEANIE_DISTANCE",
    "BEANIE_DIRECTION",
    "BEANIE_ALLOW_INDEX_DROPPING",
    "BEANIE_USE_TRANSACTION",
    "MY_URI",
)


def _step_migration_source(step_label: str) -> str:
    return f"""
from beanie import Document
from beanie.migrations import free_fall_migration


class CliEntry(Document):
    label: str
    in_transaction: bool

    class Settings:
        name = "cli_entries"


class Forward:
    @free_fall_migration(document_models=[CliEntry])
    async def apply_step(self, session):
        await CliEntry(
            label={step_label!r},
            in_transaction=bool(session.in_transaction),
        ).insert(session=session)


class Backward:
    @free_fall_migration(document_models=[CliEntry])
    async def undo_step(self, session):
        await CliEntry.find(CliEntry.label == {step_label!r}).delete(
            session=session
        )
"""


def _write_migration(directory: Path, filename: str, step_label: str) -> None:
    (directory / filename).write_text(
        _step_migration_source(step_label),
        encoding="utf-8",
    )


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = environment_without_coverage()
    for name in ENV_NAMES:
        env.pop(name, None)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    if extra:
        env.update(extra)
    return env


def _run_cli(
    *args: str,
    cwd: Path = REPOSITORY,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "beanie.executors.cli", *args],
        cwd=cwd,
        env=_child_env(env_extra),
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )


def _require_sync_replica_set(database: Database[Any]) -> None:
    if is_replica_set_reply(database.client.admin.command("hello")):
        return
    unmet(
        REQUIRE_REPLICA_SET_VARIABLE,
        "the test server is not a replica set, the test needs one "
        f"(set {DSN_VARIABLE} to a replica set)",
        "the server is not a replica set (start mongod with --replSet and "
        "run rs.initiate)",
    )


@pytest.fixture(autouse=True)
def clear_beanie_env(monkeypatch: Any) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sync_database() -> Iterator[Database[Any]]:
    client: MongoClient[Any] = MongoClient(server_dsn())
    name = unique_database_name("mig_cli_run")
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


@pytest.mark.replica_set
def test_migrations_run_defaults_forward_transaction_on_and_preserves_indexes(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    _require_sync_replica_set(sync_database)
    _write_migration(tmp_path, "20240101000001_first.py", "first")
    sync_database["cli_entries"].create_index("extra_field", name="extra_1")

    result = _run_cli(
        "migrations",
        "run",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--out",
        str(tmp_path),
    )

    assert result.returncode == 0, result.stderr
    assert "Running migrations forward, distance=unlimited" in result.stderr
    entries = list(sync_database["cli_entries"].find({}))
    assert len(entries) == 1
    assert entries[0]["label"] == "first"
    assert entries[0]["in_transaction"] is True
    assert "extra_1" in sync_database["cli_entries"].index_information()
    current = sync_database["migrations_log"].find_one({"is_current": True})
    assert current is not None
    assert current["name"] == "20240101000001_first.py"


def test_migrations_run_backward_with_distance_allow_index_dropping_and_no_transaction(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    for idx in range(1, 5):
        _write_migration(
            tmp_path, f"2024010100000{idx}_step{idx}.py", f"step{idx}"
        )

    forward = _run_cli(
        "migrations",
        "run",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--out",
        str(tmp_path),
        "--no-use-transaction",
    )
    assert forward.returncode == 0, forward.stderr
    assert {doc["label"] for doc in sync_database["cli_entries"].find({})} == {
        "step1",
        "step2",
        "step3",
        "step4",
    }
    assert all(
        doc["in_transaction"] is False
        for doc in sync_database["cli_entries"].find({})
    )

    sync_database["cli_entries"].create_index("extra_field", name="extra_1")
    assert "extra_1" in sync_database["cli_entries"].index_information()

    backward = _run_cli(
        "migrations",
        "run",
        "--backward",
        "-d",
        "3",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--out",
        str(tmp_path),
        "--allow-index-dropping",
        "--no-use-transaction",
    )
    assert backward.returncode == 0, backward.stderr
    remaining = list(sync_database["cli_entries"].find({}))
    assert [doc["label"] for doc in remaining] == ["step1"]
    assert list(sync_database["cli_entries"].index_information()) == ["_id_"]
    current = sync_database["migrations_log"].find_one({"is_current": True})
    assert current is not None
    assert current["name"] == "20240101000001_step1.py"


def test_migrations_run_accepts_connection_string_env(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    _write_migration(tmp_path, "20240101000001_env_uri.py", "from_uri_env")

    result = _run_cli(
        "migrations",
        "run",
        "--connection-string-env",
        "MY_URI",
        "--database",
        sync_database.name,
        "--out",
        str(tmp_path),
        "--no-use-transaction",
        env_extra={"MY_URI": server_dsn()},
    )

    assert result.returncode == 0, result.stderr
    entries = list(sync_database["cli_entries"].find({}))
    assert [doc["label"] for doc in entries] == ["from_uri_env"]


def test_migrations_run_with_unset_connection_string_env_is_a_usage_error(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    _write_migration(tmp_path, "20240101000001_unset_env.py", "should_not_run")

    result = _run_cli(
        "migrations",
        "run",
        "--connection-string-env",
        "MY_URI",
        "--database",
        sync_database.name,
        "--out",
        str(tmp_path),
        "--no-use-transaction",
    )

    assert result.returncode == 2
    assert "environment variable MY_URI is not set" in result.stderr
    assert sync_database["cli_entries"].count_documents({}) == 0


def test_migrations_run_accepts_connection_string_file(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    _write_migration(
        migrations_dir, "20240101000001_file_uri.py", "from_uri_file"
    )
    uri_file = tmp_path / "uri.txt"
    uri_file.write_text(f"{server_dsn()}\n", encoding="utf-8")
    uri_file.chmod(0o600)

    result = _run_cli(
        "migrations",
        "run",
        "--connection-string-file",
        str(uri_file),
        "--database",
        sync_database.name,
        "--out",
        str(migrations_dir),
        "--no-use-transaction",
    )

    assert result.returncode == 0, result.stderr
    entries = list(sync_database["cli_entries"].find({}))
    assert [doc["label"] for doc in entries] == ["from_uri_file"]


def test_migrations_run_with_empty_connection_string_file_is_a_usage_error(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    _write_migration(
        migrations_dir, "20240101000001_empty_file.py", "should_not_run"
    )
    uri_file = tmp_path / "uri.txt"
    uri_file.write_text("\n", encoding="utf-8")
    uri_file.chmod(0o600)

    result = _run_cli(
        "migrations",
        "run",
        "--connection-string-file",
        str(uri_file),
        "--database",
        sync_database.name,
        "--out",
        str(migrations_dir),
    )

    assert result.returncode == 2
    assert f"{uri_file} is empty" in result.stderr
    assert sync_database["cli_entries"].count_documents({}) == 0


def test_migrations_run_reads_database_and_path_from_environment(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    _write_migration(tmp_path, "20240101000001_from_env.py", "env_db_and_path")

    result = _run_cli(
        "migrations",
        "run",
        "--connection-string",
        server_dsn(),
        "--no-use-transaction",
        env_extra={
            "BEANIE_DB": sync_database.name,
            "BEANIE_PATH": str(tmp_path),
        },
    )

    assert result.returncode == 0, result.stderr
    entries = list(sync_database["cli_entries"].find({}))
    assert [doc["label"] for doc in entries] == ["env_db_and_path"]


@pytest.mark.parametrize(
    "uri_flag,db_flag,path_flag",
    [
        ("-uri", "-db", "-p"),
        ("--connection-uri", "--database_name", "--path"),
    ],
)
def test_migrations_run_accepts_deprecated_uri_db_and_path_flags_with_warnings(
    sync_database: Database[Any],
    tmp_path: Path,
    uri_flag: str,
    db_flag: str,
    path_flag: str,
) -> None:
    _write_migration(tmp_path, "20240101000001_old_flags.py", "old_flags")

    with pytest.warns(DeprecationWarning, match="is deprecated") as recorded:
        result = CliRunner().invoke(
            cli,
            [
                "migrations",
                "run",
                uri_flag,
                server_dsn(),
                db_flag,
                sync_database.name,
                path_flag,
                str(tmp_path),
                "--no-use-transaction",
            ],
        )

    assert result.exit_code == 0, result.output
    messages = [str(w.message) for w in recorded]
    assert any(f"{uri_flag} is deprecated" in msg for msg in messages)
    assert any(f"{db_flag} is deprecated" in msg for msg in messages)
    assert any(f"{path_flag} is deprecated" in msg for msg in messages)
    entries = list(sync_database["cli_entries"].find({}))
    assert [doc["label"] for doc in entries] == ["old_flags"]


def test_migrations_run_help_warns_about_process_lists_and_index_dropping() -> (
    None
):
    result = _run_cli("migrations", "run", "--help")

    assert result.returncode == 0, result.stderr
    text = " ".join(result.stdout.split())
    assert "--connection-string-env" in text
    assert "--connection-string-file" in text
    assert "process list" in text
    assert "remove every index" in text
    assert "touched by a migration class" in text
    assert "not declared by that class" in text
    assert "models of the application itself" in text


def test_pyproject_points_beanie_console_script_at_cli_main() -> None:
    data = tomllib.loads(
        (REPOSITORY / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert data["project"]["scripts"]["beanie"] == "beanie.executors.cli:main"

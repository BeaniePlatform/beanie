"""E2E CLI tests for `beanie migrations` group and deprecated migration aliases."""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pymongo import MongoClient
from pymongo.database import Database

from beanie.executors import cli as cli_module
from beanie.executors import migrate as migrate_module
from beanie.migrations import _template as template
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, environment_without_coverage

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
    "BEANIE_USE_TRANSACTION",
)

SIMPLE_MIGRATION = """
from beanie import Document
from beanie.migrations import free_fall_migration


class AliasEntry(Document):
    source: str

    class Settings:
        name = "alias_entries"


class Forward:
    @free_fall_migration(document_models=[AliasEntry])
    async def record_alias_run(self, session):
        await AliasEntry(source="deprecated_migrate").insert(session=session)
"""


def _run_cli(
    *args: str, cwd: Path = REPOSITORY
) -> subprocess.CompletedProcess[str]:
    env = environment_without_coverage()
    for name in ENV_NAMES:
        env.pop(name, None)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    return subprocess.run(
        [sys.executable, "-m", "beanie.executors.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )


@pytest.fixture
def sync_database() -> Iterator[Database[Any]]:
    client: MongoClient[Any] = MongoClient(server_dsn())
    name = unique_database_name("mig_cli_alias")
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


def test_migrations_group_help_lists_run_and_new() -> None:
    result = _run_cli("migrations", "--help")

    assert result.returncode == 0, result.stderr
    assert "run" in result.stdout
    assert "new" in result.stdout


def test_deprecated_new_migration_alias_warns_and_creates_file(
    tmp_path: Path,
) -> None:
    result = _run_cli(
        "new-migration",
        "-n",
        "add_things",
        "--out",
        str(tmp_path),
    )

    assert result.returncode == 0, result.stderr
    assert "warning:" in result.stderr
    assert "beanie new-migration" in result.stderr
    assert "beanie migrations new" in result.stderr
    created = list(tmp_path.glob("*_add_things.py"))
    assert len(created) == 1
    assert created[0].read_text(encoding="utf-8") == Path(
        template.__file__
    ).read_text(encoding="utf-8")


def test_deprecated_migrate_alias_help_succeeds() -> None:
    result = _run_cli("migrate", "--help")

    assert result.returncode == 0, result.stderr
    assert "--connection-string" in result.stdout
    assert "--out" in result.stdout


def test_deprecated_migrate_alias_warns_and_runs_migration(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    (tmp_path / "20240101000001_alias.py").write_text(
        SIMPLE_MIGRATION, encoding="utf-8"
    )

    result = _run_cli(
        "migrate",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--out",
        str(tmp_path),
        "--no-use-transaction",
    )

    assert result.returncode == 0, result.stderr
    assert "warning:" in result.stderr
    assert "beanie migrate" in result.stderr
    assert "beanie migrations run" in result.stderr
    entries = list(sync_database["alias_entries"].find({}))
    assert [doc["source"] for doc in entries] == ["deprecated_migrate"]
    current = sync_database["migrations_log"].find_one({"is_current": True})
    assert current is not None
    assert current["name"] == "20240101000001_alias.py"


def test_deprecated_migrate_module_attributes_warn_and_resolve() -> None:
    with pytest.warns(DeprecationWarning, match="migrate.migrations"):
        assert migrate_module.migrations is cli_module.cli
    with pytest.warns(DeprecationWarning, match="migrate.main"):
        assert migrate_module.main is cli_module.main

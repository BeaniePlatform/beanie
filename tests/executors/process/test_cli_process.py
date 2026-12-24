"""E2E CLI process tests for the `beanie` root command and account subcommands."""

import subprocess
import sys
from typing import Any

import pytest
from pymongo.database import Database

from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    return subprocess.run(
        [sys.executable, "-m", "beanie.executors.cli", *args],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )


def test_root_cli_help_lists_core_sections() -> None:
    result = _run_cli("--help")
    assert result.returncode == 0, result.stderr
    assert "Migrations" in result.stdout
    assert "Database" in result.stdout
    assert "Servers" in result.stdout
    assert "migrations" in result.stdout
    assert "admin" in result.stdout
    assert "mcp" in result.stdout


def test_admin_user_list_runs_as_a_subprocess(
    sync_database: Database[Any],
) -> None:
    pytest.importorskip("fastapi")
    result = _run_cli(
        "admin",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "user",
        "list",
    )
    assert result.returncode == 0, result.stderr
    assert "Create a role first, then a user with" in result.stdout
    assert "admin user create NAME --role ROLE" in result.stdout

"""Feature tests for `beanie migrations run` CLI error handling: unreachable
databases and missing migration folders."""

import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature


def test_a_database_that_cannot_be_reached_is_a_message(
    tmp_path: Path,
) -> None:
    db_name = unique_database_name("mig_err")
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            closed_dsn(db_name, timeout_ms=300),
            "--database",
            db_name,
            "--out",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert result.output.startswith("Error:")
    assert "server selection timeout" in result.output
    assert "Check that the server is running" in result.output


def test_a_missing_folder_is_a_clean_message_with_the_3_0_option_hint(
    tmp_path: Path,
) -> None:
    gone = tmp_path / "nothing_here"
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("mig_missing"),
            "--out",
            str(gone),
        ],
    )
    assert result.exit_code == 1
    assert "does not exist" in result.output
    assert str(gone) in result.output
    assert "Create it" in result.output
    assert "given with --out" in result.output
    assert "with -p" not in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("words", [["migrations", "run"], ["migrate"]])
def test_the_real_and_deprecated_command_names_give_the_same_missing_folder_message(
    tmp_path: Path, words: list[str]
) -> None:
    gone = tmp_path / "nothing_here"
    result = CliRunner().invoke(
        cli,
        [
            *words,
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("mig_missing"),
            "--out",
            str(gone),
        ],
    )
    assert result.exit_code == 1, words
    assert "Create it" in result.output, words
    assert "Traceback" not in result.output, words


@pytest.mark.parametrize(
    "toml_body,field_name",
    [
        (
            'connection_string = 5\ndatabase = "db"\nout = "migrations"\n',
            "connection_string",
        ),
        (
            'connection_string = "{dsn}"\ndatabase = ["a"]\nout = "migrations"\n',
            "database",
        ),
        (
            'connection_string = "{dsn}"\ndatabase = "db"\nout = 123\n',
            "out",
        ),
        (
            'connection_string = "{dsn}"\ndatabase = "db"\nout = true\n',
            "out",
        ),
        (
            'connection_string = "{dsn}"\ndatabase = "db"\nout = "migrations"\ndistance = true\n',
            "distance",
        ),
        (
            'connection_string = "{dsn}"\ndatabase = "db"\nout = "migrations"\ndistance = 1.9\n',
            "distance",
        ),
        (
            'connection_string = "{dsn}"\ndatabase = "db"\nout = "migrations"\ndistance = "1.9"\n',
            "distance",
        ),
    ],
)
def test_migration_settings_rejects_invalid_toml_types(
    tmp_path: Path, toml_body: str, field_name: str
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.beanie.migrations]\n" + toml_body.format(dsn=server_dsn()),
        encoding="utf-8",
    )
    script = (
        "from beanie.exceptions import MigrationSettingsError\n"
        "from beanie.executors.migrate import MigrationSettings\n"
        "try:\n"
        "    MigrationSettings()\n"
        "except MigrationSettingsError as err:\n"
        "    assert err.beanie_hint, 'missing hint'\n"
        "    print('ERR:' + str(err))\n"
        "else:\n"
        "    raise AssertionError('MigrationSettingsError was not raised')\n"
    )
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    for var in (
        "BEANIE_URI",
        "BEANIE_CONNECTION_URI",
        "BEANIE_CONNECTION_STRING",
        "BEANIE_MONGODB_DSN",
        "BEANIE_MONGODB_URI",
        "BEANIE_DB",
        "BEANIE_DATABASE",
        "BEANIE_DATABASE_NAME",
        "BEANIE_OUT",
        "BEANIE_PATH",
        "BEANIE_DISTANCE",
    ):
        env.pop(var, None)
    done = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert field_name in done.stdout


def test_migrations_run_refuses_forward_and_backward_together(
    tmp_path: Path,
) -> None:
    result = CliRunner().invoke(
        cli,
        [
            "migrations",
            "run",
            "--forward",
            "--backward",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("mig_dir"),
            "--out",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--forward" in result.output
    assert "--backward" in result.output
    assert "Traceback" not in result.output

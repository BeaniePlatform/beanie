"""Contract tests for `beanie migrations` option spellings, alias conflict
refusal, removed v3-only flags, and released `MigrationSettings` aliases."""

from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner

from beanie.exceptions import MigrationSettingsError
from beanie.executors import migrate
from beanie.executors.cli import cli
from beanie.executors.migrate import MigrationSettings
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python_json,
)

pytestmark = pytest.mark.contract

ALIASES = [
    ("-uri", "--connection-string"),
    ("--connection-uri", "--connection-string"),
    ("-db", "--database"),
    ("--database_name", "--database"),
    ("-p", "--out"),
    ("--path", "--out"),
]


def _arguments(tmp_path: Path, **replace: str) -> list[str]:
    values = {
        "--connection-string": server_dsn(),
        "--database": unique_database_name("mig_names"),
        "--out": str(tmp_path),
    }
    args: list[str] = []
    for name, value in values.items():
        args += [replace.get(name, name), value]
    return [*args, "--no-use-transaction"]


def _run(*args: str) -> Any:
    return CliRunner().invoke(cli, ["migrations", "run", *args])


@pytest.mark.parametrize("alias, main", ALIASES)
def test_a_main_name_and_its_alias_together_are_refused(
    tmp_path: Path, alias: str, main: str
) -> None:
    value = {
        "--connection-string": server_dsn(),
        "--database": unique_database_name("mig_dup"),
    }.get(main, str(tmp_path))
    result = _run(*_arguments(tmp_path), alias, value)
    assert result.exit_code == 2
    assert alias in result.output
    assert main in result.output
    assert "Traceback" not in result.output


def test_two_released_spellings_of_one_option_are_refused(
    tmp_path: Path,
) -> None:
    dsn = server_dsn()
    result = _run(
        "-uri",
        dsn,
        "--connection-uri",
        dsn,
        "--database",
        unique_database_name("mig_dup"),
        "--out",
        str(tmp_path),
    )
    assert result.exit_code == 2
    assert "-uri and --connection-uri" in result.output
    assert "--connection-string" in result.output


@pytest.mark.parametrize("old", ["--uri", "--uri-env", "--uri-file"])
def test_the_spellings_that_only_v3_had_are_gone(
    tmp_path: Path, old: str
) -> None:
    result = _run(*_arguments(tmp_path), old, "x")
    assert result.exit_code == 2
    assert "No such option" in result.output


def test_the_three_spellings_of_one_option_are_the_main_and_the_released() -> (
    None
):
    ctx = click.Context(cli)
    group = cli.get_command(ctx, "migrations")
    assert isinstance(group, click.Group)
    command = group.get_command(ctx, "run")
    assert command is not None
    names = {
        "connection_string",
        "connection_string_env",
        "connection_string_file",
        "database",
        "out",
    }
    spelled = {
        option
        for param in command.params
        for option in param.opts
        if param.name in names or (param.name or "").startswith("old_")
    }
    assert spelled == {
        "--connection-string",
        "--connection-string-env",
        "--connection-string-file",
        "-uri",
        "--connection-uri",
        "--database",
        "-db",
        "--database_name",
        "--path",
        "-p",
        "--out",
    }


@pytest.mark.parametrize(
    "old, new",
    [
        ("connection_uri", "connection_string"),
        ("database_name", "database"),
        ("path", "out"),
    ],
)
def test_a_released_setting_name_works_and_warns(old: str, new: str) -> None:
    required = {
        "connection_string": server_dsn(),
        "database": "shop",
        "out": "migrations",
    }
    given: dict[str, Any] = {
        old if key == new else key: value for key, value in required.items()
    }
    with pytest.warns(
        DeprecationWarning, match=f"{old} is deprecated, use {new}"
    ):
        settings = MigrationSettings(**given)
    assert getattr(settings, new) is not None
    with pytest.warns(
        DeprecationWarning, match=f"{old} is deprecated, use {new}"
    ):
        assert getattr(settings, old) == getattr(settings, new)


def test_a_setting_given_by_both_names_is_refused() -> None:
    dsn = server_dsn()
    with pytest.raises(MigrationSettingsError) as caught:
        MigrationSettings(
            connection_string=dsn,
            database="shop",
            out="migrations",
            connection_uri=dsn,
        )
    assert "connection_string" in str(caught.value)
    assert "connection_uri" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "remove the old name" in caught.value.beanie_hint


def test_the_toml_keys_main_and_released(tmp_path: Path) -> None:
    dsn = server_dsn()
    env = environment_without_coverage()
    for name in (
        "BEANIE_URI",
        "BEANIE_CONNECTION_URI",
        "BEANIE_CONNECTION_STRING",
        "BEANIE_MONGODB_DSN",
        "BEANIE_MONGODB_URI",
        "BEANIE_DB",
        "BEANIE_DB_NAME",
        "BEANIE_DATABASE_NAME",
        "BEANIE_PATH",
    ):
        env.pop(name, None)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )

    (tmp_path / "pyproject.toml").write_text(
        f'[tool.beanie.migrations]\nconnection_string = "{dsn}"\n'
        'database = "d"\nout = "o"\n',
        encoding="utf-8",
    )
    main_result = run_python_json(
        """
import json, warnings
from beanie.executors.migrate import MigrationSettings

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    settings = MigrationSettings()
print(json.dumps({
    "connection_string": settings.connection_string,
    "database": settings.database,
    "warnings": len(caught),
}))
""",
        cwd=tmp_path,
        env=env,
        isolated=False,
    )
    assert main_result == {
        "connection_string": dsn,
        "database": "d",
        "warnings": 0,
    }

    (tmp_path / "pyproject.toml").write_text(
        f'[tool.beanie.migrations]\nconnection_uri = "{dsn}"\n'
        'database_name = "d"\npath = "o"\n',
        encoding="utf-8",
    )
    released_result = run_python_json(
        """
import json, warnings
from beanie.executors.migrate import MigrationSettings

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    settings = MigrationSettings()
print(json.dumps({
    "connection_string": settings.connection_string,
    "database": settings.database,
    "warnings": [str(item.message) for item in caught],
}))
""",
        cwd=tmp_path,
        env=env,
        isolated=False,
    )
    assert released_result["connection_string"] == dsn
    assert released_result["database"] == "d"
    assert len(released_result["warnings"]) == 3
    assert all("is deprecated" in msg for msg in released_result["warnings"])


def test_unknown_attribute_on_migrate_module_is_attribute_error() -> None:
    with pytest.raises(AttributeError):
        migrate.no_such_name

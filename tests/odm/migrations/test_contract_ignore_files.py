"""Contract tests for `ignore_files` settings validation and source precedence."""

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import MongoClient

from beanie.exceptions import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings, migrate
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python,
    run_python_json,
)

pytestmark = pytest.mark.contract

FIRST = "20240101_first.py"
SECOND = "20240102_second.py"
THIRD = "20240103_third.py"
ENV = "BEANIE_IGNORE_FILES"
CLEARED_ENV_NAMES = (ENV, "BEANIE_URI", "BEANIE_DB", "BEANIE_PATH")


@pytest.fixture(autouse=True)
def clear_ignore_env(monkeypatch: Any) -> None:
    for variable in CLEARED_ENV_NAMES:
        monkeypatch.delenv(variable, raising=False)


def _write_toml(directory: Path, text: str) -> None:
    (directory / "pyproject.toml").write_text(
        "[tool.beanie.migrations]\n" + text, encoding="utf-8"
    )


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = environment_without_coverage()
    for name in CLEARED_ENV_NAMES:
        env.pop(name, None)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    if extra:
        env.update(extra)
    return env


def _run_json(
    tmp_path: Path, code: str, env_extra: dict[str, str] | None = None
) -> Any:
    return run_python_json(
        code,
        cwd=tmp_path,
        env=_child_env(env_extra),
        isolated=False,
    )


def test_the_default_is_an_empty_list(tmp_path: Path) -> None:
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

given = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"ignore_files": list(given.ignore_files)}}))
""",
    )
    assert result == {"ignore_files": []}


def test_the_option_value_reaches_the_settings(tmp_path: Path) -> None:
    given = MigrationSettings(
        connection_string=server_dsn(),
        database="shop",
        out=tmp_path,
        ignore_files=[FIRST, SECOND],
    )
    assert list(given.ignore_files) == [FIRST, SECOND]


def test_the_same_name_twice_counts_once(tmp_path: Path) -> None:
    given = MigrationSettings(
        connection_string=server_dsn(),
        database="shop",
        out=tmp_path,
        ignore_files=[FIRST, SECOND, FIRST],
    )
    assert sorted(given.ignore_files) == [FIRST, SECOND]


def test_the_list_of_pyproject_is_read(tmp_path: Path) -> None:
    _write_toml(tmp_path, f'ignore_files = ["{FIRST}", "{SECOND}"]\n')
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

given = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"ignore_files": sorted(given.ignore_files)}}))
""",
    )
    assert result == {"ignore_files": [FIRST, SECOND]}


def test_an_empty_list_in_pyproject_ignores_nothing(tmp_path: Path) -> None:
    _write_toml(tmp_path, "ignore_files = []\n")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

given = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"ignore_files": list(given.ignore_files)}}))
""",
    )
    assert result == {"ignore_files": []}


@pytest.mark.parametrize(
    "bad",
    ['"a.py"', "5", '["a.py", 5]', "[[]]", "true", '[""]', '["a.py", ""]'],
)
def test_a_setting_that_is_not_a_list_of_names_is_refused(
    tmp_path: Path, bad: str
) -> None:
    _write_toml(tmp_path, f"ignore_files = {bad}\n")
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.exceptions import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings(
        connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
    )
except MigrationSettingsError as error:
    print(json.dumps({{"message": str(error), "hint": error.beanie_hint}}))
else:
    raise AssertionError("MigrationSettingsError was not raised")
""",
    )
    assert "ignore_files" in result["message"]
    assert "list of file names" in result["hint"]
    assert "ignore_files =" in result["hint"]


@pytest.mark.parametrize("bad", ["a.py", 5, [5], ["a.py", None], [""]])
def test_a_wrong_value_given_to_the_settings_is_refused(
    tmp_path: Path, bad: Any
) -> None:
    with pytest.raises(MigrationSettingsError) as raised:
        MigrationSettings(
            connection_string=server_dsn(),
            database="shop",
            out=tmp_path,
            ignore_files=bad,
        )
    assert "ignore_files" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert "list of file names" in raised.value.beanie_hint
    assert "ignore_files =" in raised.value.beanie_hint


@pytest.mark.parametrize(
    "value,expected",
    [
        ("a.py", ["a.py"]),
        ("a.py, b.py", ["a.py", "b.py"]),
        ("  a.py  ,b.py  ", ["a.py", "b.py"]),
        ("a.py,,b.py", ["a.py", "b.py"]),
        ("a.py,", ["a.py"]),
        (",a.py", ["a.py"]),
        ("a.py,a.py", ["a.py"]),
    ],
)
def test_the_environment_variable_is_a_list_of_names(
    tmp_path: Path,
    monkeypatch: Any,
    value: str,
    expected: list[str],
) -> None:
    monkeypatch.setenv(ENV, value)
    given = MigrationSettings(
        connection_string=server_dsn(),
        database="shop",
        out=tmp_path,
    )
    assert list(given.ignore_files) == expected


@pytest.mark.parametrize("value", ["", "   ", ",", " , ,, "])
def test_an_empty_variable_counts_as_not_set(
    tmp_path: Path, value: str
) -> None:
    _write_toml(tmp_path, f'ignore_files = ["{SECOND}"]\n')
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

given = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"ignore_files": list(given.ignore_files)}}))
""",
        env_extra={ENV: value},
    )
    assert result == {"ignore_files": [SECOND]}


def test_the_variable_wins_over_pyproject_and_is_not_merged(
    tmp_path: Path,
) -> None:
    _write_toml(tmp_path, f'ignore_files = ["{SECOND}"]\n')
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

given = MigrationSettings(
    connection_string={dsn!r}, database="shop", out={str(tmp_path)!r}
)
print(json.dumps({{"ignore_files": list(given.ignore_files)}}))
""",
        env_extra={ENV: FIRST},
    )
    assert result == {"ignore_files": [FIRST]}


def test_the_option_wins_over_the_variable_and_pyproject(
    tmp_path: Path,
) -> None:
    _write_toml(tmp_path, f'ignore_files = ["{SECOND}"]\n')
    dsn = server_dsn()
    result = _run_json(
        tmp_path,
        f"""
import json
from beanie.executors.migrate import MigrationSettings

given = MigrationSettings(
    connection_string={dsn!r},
    database="shop",
    out={str(tmp_path)!r},
    ignore_files=[{FIRST!r}],
)
print(json.dumps({{"ignore_files": list(given.ignore_files)}}))
""",
        env_extra={ENV: THIRD},
    )
    assert result == {"ignore_files": [FIRST]}


def test_an_empty_name_on_the_command_line_is_a_usage_error(
    tmp_path: Path,
) -> None:
    result = CliRunner().invoke(
        migrate,
        [
            "--connection-string",
            server_dsn(),
            "--database",
            "shop",
            "--out",
            str(tmp_path),
            "--no-use-transaction",
            "--ignore-file",
            "",
        ],
    )
    assert result.exit_code == 2
    assert "ignore_files" in result.output


def test_a_wrong_setting_stops_the_command_before_any_client(
    tmp_path: Path,
) -> None:
    _write_toml(tmp_path, "ignore_files = 5\n")
    db_name = unique_database_name("ignore_bad_toml")
    done = run_python(
        "import sys; from beanie.executors.migrate import migrate; "
        "migrate.main(sys.argv[1:])",
        args=[
            "--connection-string",
            server_dsn(),
            "--database",
            db_name,
            "--out",
            str(tmp_path),
            "--no-use-transaction",
        ],
        cwd=tmp_path,
        env=_child_env(),
        isolated=False,
    )
    assert done.returncode == 2
    assert "ignore_files" in done.stderr
    client: MongoClient[Any] = MongoClient(server_dsn())
    try:
        assert db_name not in client.list_database_names()
    finally:
        client.close()

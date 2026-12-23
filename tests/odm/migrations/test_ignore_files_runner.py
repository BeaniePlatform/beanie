"""Feature tests for `ignore_files` migration runner behavior and warnings."""

import asyncio
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo import MongoClient
from pymongo.database import Database

from beanie.exceptions import MigrationError
from beanie.executors.migrate import MigrationSettings, migrate, run_migrate
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python,
    run_python_json,
)

pytestmark = pytest.mark.feature

FIRST = "20240101_first.py"
SECOND = "20240102_second.py"
THIRD = "20240103_third.py"

GOOD_FILE = """
from beanie import Document
from beanie.migrations import free_fall_migration

NAME = "{name}"


class IgnoreMark(Document):
    name: str
    way: str

    class Settings:
        name = "ignore_marks"


class Forward:
    @free_fall_migration(document_models=[IgnoreMark])
    async def go(self, session):
        await IgnoreMark(name=NAME, way="forward").insert(session=session)


class Backward:
    @free_fall_migration(document_models=[IgnoreMark])
    async def go(self, session):
        await IgnoreMark(name=NAME, way="backward").insert(session=session)
"""

BROKEN_FILE = "this is not python at all (\n"

ENV = "BEANIE_IGNORE_FILES"
CLEARED_ENV_NAMES = (ENV, "BEANIE_URI", "BEANIE_DB", "BEANIE_PATH")

TAIL = (
    "Ignored files are not run and not marked as applied or undone. "
    "Remove {source} when they are no longer needed."
)
OPTION = "the option --ignore-file"
SETTING = "the setting ignore_files in pyproject.toml"
VARIABLE = "the variable BEANIE_IGNORE_FILES"


@pytest.fixture(autouse=True)
def clear_ignore_env(monkeypatch: Any) -> None:
    for variable in CLEARED_ENV_NAMES:
        monkeypatch.delenv(variable, raising=False)


@pytest.fixture
def database() -> Iterator[Database[Any]]:
    client: MongoClient[Any] = MongoClient(server_dsn())
    name = unique_database_name("ignore_run")
    client.drop_database(name)
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "migrations"
    path.mkdir()
    for name in (FIRST, SECOND, THIRD):
        _write(path, name)
    return path


def _write(path: Path, name: str, broken: bool = False) -> None:
    text = BROKEN_FILE if broken else GOOD_FILE.format(name=name)
    (path / name).write_text(text, encoding="utf-8")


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


def _run(database: Database[Any], path: Path, **options: Any) -> None:
    given = {
        "connection_string": server_dsn(),
        "database": database.name,
        "out": path,
        "use_transaction": False,
        **options,
    }
    asyncio.run(run_migrate(MigrationSettings(**given)))


def _invoke(database: Database[Any], path: Path, *arguments: str) -> Any:
    return CliRunner().invoke(
        migrate,
        [
            "--connection-string",
            server_dsn(),
            "--database",
            database.name,
            "--out",
            str(path),
            "--no-use-transaction",
            *arguments,
        ],
    )


def _invoke_in_folder(
    cwd: Path,
    database: Database[Any],
    path: Path,
    *arguments: str,
    env_extra: dict[str, str] | None = None,
) -> Any:
    return run_python(
        "import sys; from beanie.executors.cli import cli; "
        "cli.main(sys.argv[1:])",
        args=[
            "migrations",
            "run",
            "--connection-string",
            server_dsn(),
            "--database",
            database.name,
            "--out",
            str(path),
            "--no-use-transaction",
            *arguments,
        ],
        cwd=cwd,
        env=_child_env(env_extra),
        isolated=False,
    )


def _marks(database: Database[Any]) -> list[tuple[str, str]]:
    return [
        (item["name"], item["way"])
        for item in database["ignore_marks"].find({}, sort=[("_id", 1)])
    ]


def _current(database: Database[Any]) -> str | None:
    found = database["migrations_log"].find_one({"is_current": True})
    return None if found is None else found["name"]


def _warning_text(names: str, source: str) -> str:
    return (
        f"Ignoring migration files: {names} (from {source}). "
        + TAIL.format(source=source)
    )


def _warnings_of(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name.startswith("beanie.")
    ]


def _capture_warnings_in_folder(
    cwd: Path,
    database: Database[Any],
    path: Path,
    *,
    env_extra: dict[str, str] | None = None,
) -> list[str]:
    dsn = server_dsn()
    result = run_python_json(
        f"""
import asyncio
import json
import logging
from beanie.executors.migrate import MigrationSettings, run_migrate

records = []

class Collector(logging.Handler):
    def emit(self, record):
        if record.levelno == logging.WARNING and record.name.startswith("beanie."):
            records.append(record.getMessage())

root = logging.getLogger("beanie")
handler = Collector()
root.addHandler(handler)
root.setLevel(logging.WARNING)
asyncio.run(
    run_migrate(
        MigrationSettings(
            connection_string={dsn!r},
            database={database.name!r},
            out={str(path)!r},
            use_transaction=False,
        )
    )
)
print(json.dumps(records))
""",
        cwd=cwd,
        env=_child_env(env_extra),
        isolated=False,
    )
    assert isinstance(result, list)
    return result


# CLI integration with runner


def test_the_option_can_be_given_once_and_twice(
    folder: Path, database: Database[Any]
) -> None:
    _write(folder, FIRST, broken=True)
    _write(folder, SECOND, broken=True)
    one = _invoke(database, folder, "--ignore-file", FIRST)
    assert one.exit_code == 1
    assert SECOND in one.output
    both = _invoke(
        database, folder, "--ignore-file", FIRST, "--ignore-file", SECOND
    )
    assert both.exit_code == 1
    assert FIRST in both.output
    assert "was skipped" in both.output
    assert "cannot be run" in both.output
    assert "--ignore-file" in both.output
    assert _marks(database) == []


def test_an_ignored_broken_file_does_not_stop_a_run_that_skips_it(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    _write(folder, FIRST, broken=True)
    result = _invoke(database, folder, "--ignore-file", FIRST)
    assert result.exception is None, result.output
    assert result.exit_code == 0
    assert _current(database) == THIRD


def test_a_broken_file_that_is_not_ignored_stops_the_run(
    folder: Path, database: Database[Any]
) -> None:
    _write(folder, SECOND, broken=True)
    result = _invoke(database, folder)
    assert result.exit_code == 1
    assert SECOND in result.output
    assert _marks(database) == []


def test_the_option_works_through_the_command_line_to_the_loader(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder, distance=1)
    _write(folder, FIRST, broken=True)
    _write(folder, THIRD, broken=True)
    result = _invoke(
        database,
        folder,
        "-d",
        "1",
        "--ignore-file",
        FIRST,
        "--ignore-file",
        THIRD,
    )
    assert result.exception is None, result.output
    assert _marks(database) == [(FIRST, "forward"), (SECOND, "forward")]
    assert _current(database) == SECOND


def test_the_command_line_list_wins_over_pyproject(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder, distance=1)
    _write_toml(folder.parent, f'ignore_files = ["{SECOND}"]\n')
    done = _invoke_in_folder(
        folder.parent, database, folder, "-d", "1", "--ignore-file", THIRD
    )
    assert done.returncode == 0, done.stderr
    assert _current(database) == SECOND


def test_no_option_leaves_the_list_of_pyproject_in_force(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder, distance=1)
    _write_toml(folder.parent, f'ignore_files = ["{SECOND}"]\n')
    done = _invoke_in_folder(folder.parent, database, folder, "-d", "1")
    assert done.returncode == 1
    assert SECOND in done.stderr
    assert _current(database) == FIRST


def test_the_variable_is_used_by_the_command(
    folder: Path, database: Database[Any], monkeypatch: Any
) -> None:
    _run(database, folder)
    _write(folder, FIRST, broken=True)
    monkeypatch.setenv(ENV, f" {FIRST} , ")
    result = _invoke(database, folder)
    assert result.exception is None, result.output
    assert result.exit_code == 0


# Runner rules for ignored files


def test_a_forward_run_with_the_ignored_file_before_the_current_one(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    _write(folder, SECOND, broken=True)
    _run(database, folder, ignore_files=[FIRST, SECOND, THIRD])
    assert _current(database) == THIRD
    assert len(_marks(database)) == 3


def test_a_needed_file_cannot_be_ignored_going_forward(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder, distance=1)
    with pytest.raises(MigrationError) as raised:
        _run(database, folder, ignore_files=[SECOND])
    assert SECOND in str(raised.value)
    assert "was skipped" in str(raised.value)
    assert "cannot be run" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert "without --ignore-file" in raised.value.beanie_hint
    assert _marks(database) == [(FIRST, "forward")]
    assert _current(database) == FIRST


def test_a_file_after_the_range_of_a_forward_run_may_be_ignored(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder, distance=1)
    _write(folder, THIRD, broken=True)
    _run(database, folder, distance=1, ignore_files=[THIRD])
    assert _current(database) == SECOND


def test_a_needed_file_cannot_be_ignored_in_the_middle_of_a_long_run(
    folder: Path, database: Database[Any]
) -> None:
    with pytest.raises(MigrationError) as raised:
        _run(database, folder, ignore_files=[THIRD])
    assert THIRD in str(raised.value)
    assert "was skipped" in str(raised.value)
    assert "cannot be run" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert "without --ignore-file" in raised.value.beanie_hint
    assert _marks(database) == []
    assert _current(database) is None


def test_a_backward_run_may_ignore_a_file_outside_its_range(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    _write(folder, FIRST, broken=True)
    _run(
        database,
        folder,
        direction="BACKWARD",
        distance=1,
        ignore_files=[FIRST],
    )
    assert _current(database) == SECOND
    assert _marks(database)[-1] == (THIRD, "backward")


def test_a_file_that_has_to_be_undone_cannot_be_ignored(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    before = _marks(database)
    with pytest.raises(MigrationError) as raised:
        _run(
            database,
            folder,
            direction="BACKWARD",
            distance=2,
            ignore_files=[SECOND],
        )
    assert SECOND in str(raised.value)
    assert "was skipped" in str(raised.value)
    assert "cannot be undone" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert "without --ignore-file" in raised.value.beanie_hint
    assert _marks(database) == before
    assert _current(database) == THIRD


def test_the_current_file_may_be_ignored_going_forward_not_backward(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder, distance=2)
    _write(folder, SECOND, broken=True)
    _run(database, folder, ignore_files=[SECOND])
    assert _current(database) == THIRD
    _write(folder, THIRD, broken=True)
    with pytest.raises(MigrationError) as raised:
        _run(
            database,
            folder,
            direction="BACKWARD",
            distance=1,
            ignore_files=[SECOND, THIRD],
        )
    assert THIRD in str(raised.value)
    assert "was skipped" in str(raised.value)
    assert "cannot be undone" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert "without --ignore-file" in raised.value.beanie_hint
    assert _current(database) == THIRD


@pytest.mark.parametrize(
    "unknown",
    ["20240199_missing.py", "20240101_first", "sub/20240101_first.py"],
)
def test_a_name_without_a_file_is_refused_before_anything_runs(
    folder: Path, database: Database[Any], unknown: str
) -> None:
    with pytest.raises(MigrationError) as raised:
        _run(database, folder, ignore_files=[FIRST, unknown])
    assert "No migration file" in str(raised.value)
    assert unknown in str(raised.value)
    assert "cannot be skipped" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert (
        "Check the names given with --ignore-file" in raised.value.beanie_hint
    )
    assert _marks(database) == []
    assert _current(database) is None


def test_an_unknown_name_is_found_even_when_there_is_nothing_to_do(
    folder: Path, database: Database[Any]
) -> None:
    with pytest.raises(MigrationError) as raised:
        _run(
            database,
            folder,
            direction="BACKWARD",
            ignore_files=["20240199_missing.py"],
        )
    assert "No migration file" in str(raised.value)
    assert "20240199_missing.py" in str(raised.value)
    assert "cannot be skipped" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert (
        "Check the names given with --ignore-file" in raised.value.beanie_hint
    )


def test_an_unknown_name_of_the_variable_is_a_migration_error(
    folder: Path, database: Database[Any], monkeypatch: Any
) -> None:
    monkeypatch.setenv(ENV, "20240199_missing.py")
    with pytest.raises(MigrationError) as raised:
        _run(database, folder)
    assert "No migration file" in str(raised.value)
    assert "20240199_missing.py" in str(raised.value)
    assert "cannot be skipped" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert (
        "Check the names given with --ignore-file" in raised.value.beanie_hint
    )
    assert _marks(database) == []


def test_an_ignored_file_is_not_marked_as_applied_or_undone(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    _write(folder, FIRST, broken=True)
    _run(database, folder, ignore_files=[FIRST])
    assert _marks(database) == [
        (FIRST, "forward"),
        (SECOND, "forward"),
        (THIRD, "forward"),
    ]
    with pytest.raises(MigrationError) as raised:
        _run(
            database,
            folder,
            direction="BACKWARD",
            distance=3,
            ignore_files=[FIRST, SECOND],
        )
    assert SECOND in str(raised.value)
    assert "was skipped" in str(raised.value)
    assert "cannot be undone" in str(raised.value)
    assert raised.value.beanie_hint is not None
    assert "without --ignore-file" in raised.value.beanie_hint


# Warnings for ignored files


def test_the_option_names_itself_in_the_warning(
    folder: Path, database: Database[Any], caplog: pytest.LogCaptureFixture
) -> None:
    _run(database, folder)
    with caplog.at_level(logging.WARNING):
        result = _invoke(database, folder, "--ignore-file", FIRST)
    assert result.exception is None, result.output
    [record] = _warnings_of(caplog)
    assert record.getMessage() == _warning_text(FIRST, OPTION)


def test_the_setting_names_itself_in_the_warning(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    _write_toml(folder.parent, f'ignore_files = ["{SECOND}"]\n')
    warnings = _capture_warnings_in_folder(folder.parent, database, folder)
    assert warnings == [_warning_text(SECOND, SETTING)]


def test_the_variable_names_itself_in_the_warning(
    folder: Path,
    database: Database[Any],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: Any,
) -> None:
    _run(database, folder)
    monkeypatch.setenv(ENV, THIRD)
    with caplog.at_level(logging.WARNING):
        _run(database, folder)
    [record] = _warnings_of(caplog)
    assert record.getMessage() == _warning_text(THIRD, VARIABLE)


def test_one_message_with_the_names_sorted_and_once(
    folder: Path, database: Database[Any], caplog: pytest.LogCaptureFixture
) -> None:
    _run(database, folder)
    with caplog.at_level(logging.WARNING):
        _run(database, folder, ignore_files=[THIRD, FIRST, SECOND, FIRST])
    [record] = _warnings_of(caplog)
    assert record.getMessage() == _warning_text(
        f"{FIRST}, {SECOND}, {THIRD}", OPTION
    )


def test_only_the_source_that_decides_is_named(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    _write_toml(folder.parent, f'ignore_files = ["{FIRST}"]\n')
    env_warnings = _capture_warnings_in_folder(
        folder.parent, database, folder, env_extra={ENV: SECOND}
    )
    assert env_warnings == [_warning_text(SECOND, VARIABLE)]
    done = _invoke_in_folder(
        folder.parent,
        database,
        folder,
        "--ignore-file",
        THIRD,
        env_extra={ENV: SECOND},
    )
    assert done.returncode == 0, done.stderr
    assert _warning_text(THIRD, OPTION) in done.stderr


def test_nothing_ignored_gives_no_warning(
    folder: Path, database: Database[Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _run(database, folder)
        _run(database, folder, ignore_files=[])
    assert _warnings_of(caplog) == []


def test_a_refused_run_writes_no_warning(
    folder: Path, database: Database[Any], caplog: pytest.LogCaptureFixture
) -> None:
    _run(database, folder, distance=1)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(MigrationError) as skipped_err:
            _run(database, folder, ignore_files=[SECOND])
        with pytest.raises(MigrationError) as missing_err:
            _run(database, folder, ignore_files=["20240199_missing.py"])
    assert SECOND in str(skipped_err.value)
    assert "was skipped" in str(skipped_err.value)
    assert "cannot be run" in str(skipped_err.value)
    assert skipped_err.value.beanie_hint is not None
    assert "without --ignore-file" in skipped_err.value.beanie_hint
    assert "No migration file" in str(missing_err.value)
    assert "20240199_missing.py" in str(missing_err.value)
    assert missing_err.value.beanie_hint is not None
    assert (
        "Check the names given with --ignore-file"
        in missing_err.value.beanie_hint
    )
    assert _warnings_of(caplog) == []
    assert _current(database) == FIRST


def test_a_run_with_nothing_to_do_still_writes_the_warning(
    folder: Path, database: Database[Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _run(database, folder, direction="BACKWARD", ignore_files=[THIRD])
    [record] = _warnings_of(caplog)
    assert record.getMessage() == _warning_text(THIRD, OPTION)
    _run(database, folder)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        _run(database, folder, ignore_files=[FIRST])
    assert len(_warnings_of(caplog)) == 1


def test_two_runs_write_a_warning_each(
    folder: Path, database: Database[Any], caplog: pytest.LogCaptureFixture
) -> None:
    _run(database, folder)
    with caplog.at_level(logging.WARNING):
        _run(database, folder, ignore_files=[FIRST])
        _run(database, folder, ignore_files=[FIRST])
    assert len(_warnings_of(caplog)) == 2


def test_the_warning_is_before_the_first_migration(
    folder: Path, database: Database[Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        _run(database, folder, ignore_files=[THIRD], distance=2)
    messages = [record.getMessage() for record in caplog.records]
    warned = next(
        index
        for index, message in enumerate(messages)
        if message.startswith("Ignoring migration files")
    )
    ran = [
        index
        for index, message in enumerate(messages)
        if message.startswith("Running migrations")
    ]
    assert ran
    assert warned < ran[0]


def test_the_command_line_shows_the_warning_on_the_error_stream(
    folder: Path, database: Database[Any]
) -> None:
    _run(database, folder)
    done = _invoke_in_folder(
        folder.parent, database, folder, "--ignore-file", FIRST
    )
    assert done.returncode == 0, done.stderr
    assert _warning_text(FIRST, OPTION) in done.stderr

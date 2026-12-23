"""Feature tests for multi-file migration directions and distances (M08-M11)."""

from pathlib import Path

import pytest

from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import RunningDirections
from tests.support.database import scratch_database, server_dsn

pytestmark = pytest.mark.feature


def _single_replace_migration(old_value: str, new_value: str) -> str:
    return f"""
from beanie import Document
from beanie.migrations import iterative_migration


class Note(Document):
    title: str

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration()
    async def step_forward(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == {old_value!r}:
            output_document.title = {new_value!r}


class Backward:
    @iterative_migration()
    async def step_backward(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == {new_value!r}:
            output_document.title = {old_value!r}
"""


def _pair_replace_migration(
    first_old: str, first_new: str, second_old: str, second_new: str
) -> str:
    return f"""
from beanie import Document
from beanie.migrations import iterative_migration


class Note(Document):
    title: str

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration()
    async def replace_first(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == {first_old!r}:
            output_document.title = {first_new!r}

    @iterative_migration()
    async def replace_second(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == {second_old!r}:
            output_document.title = {second_new!r}


class Backward:
    @iterative_migration()
    async def restore_second(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == {second_new!r}:
            output_document.title = {second_old!r}

    @iterative_migration()
    async def restore_first(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == {first_new!r}:
            output_document.title = {first_old!r}
"""


NO_FORWARD_MIGRATION = """
from beanie import Document
from beanie.migrations import iterative_migration


class Note(Document):
    title: str

    class Settings:
        name = "notes"


class Backward:
    @iterative_migration()
    async def noop_backward(
        self, input_document: Note, output_document: Note
    ):
        pass
"""


def _write_reversible_suite(folder: Path) -> None:
    (folder / "20240101000001_one.py").write_text(
        _single_replace_migration("1", "one")
    )
    (folder / "20240101000002_two.py").write_text(
        _single_replace_migration("2", "two")
    )
    (folder / "20240101000004_four_five.py").write_text(
        _pair_replace_migration("4", "four", "5", "five")
    )
    (folder / "20240101000005_six_seven.py").write_text(
        _pair_replace_migration("6", "six", "7", "seven")
    )


async def _seed_seven_notes(database) -> None:
    await database["notes"].insert_many(
        [{"title": str(index)} for index in range(1, 8)]
    )


async def _titles(database) -> set[str]:
    rows = await database["notes"].find({}).to_list()
    return {row["title"] for row in rows}


async def _current_log_name(database) -> str | None:
    entry = await database["migrations_log"].find_one({"is_current": True})
    return None if entry is None else entry["name"]


def _settings(folder: Path, database_name: str, **extra) -> MigrationSettings:
    return MigrationSettings(
        connection_string=server_dsn(),
        database=database_name,
        out=str(folder),
        use_transaction=False,
        **extra,
    )


async def test_forward_stepping_with_distance_one_including_no_forward_file(
    tmp_path: Path,
) -> None:
    _write_reversible_suite(tmp_path)
    (tmp_path / "20240101000003_no_forward.py").write_text(
        NO_FORWARD_MIGRATION
    )
    async with scratch_database("mig_step1") as database:
        await _seed_seven_notes(database)
        step = _settings(
            tmp_path,
            database.name,
            distance=1,
            direction=RunningDirections.FORWARD,
        )

        await run_migrate(step)
        assert await _titles(database) == {
            "one",
            "2",
            "3",
            "4",
            "5",
            "6",
            "7",
        }
        assert await _current_log_name(database) == "20240101000001_one.py"

        await run_migrate(step)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "4",
            "5",
            "6",
            "7",
        }
        assert await _current_log_name(database) == "20240101000002_two.py"

        await run_migrate(step)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "4",
            "5",
            "6",
            "7",
        }
        assert (
            await _current_log_name(database) == "20240101000003_no_forward.py"
        )

        await run_migrate(step)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "6",
            "7",
        }
        assert (
            await _current_log_name(database) == "20240101000004_four_five.py"
        )

        await run_migrate(step)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }
        assert (
            await _current_log_name(database) == "20240101000005_six_seven.py"
        )

        await run_migrate(step)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }
        assert (
            await _current_log_name(database) == "20240101000005_six_seven.py"
        )


async def test_forward_and_backward_stepping_with_distance_two(
    tmp_path: Path,
) -> None:
    _write_reversible_suite(tmp_path)
    async with scratch_database("mig_step2") as database:
        await _seed_seven_notes(database)
        forward_two = _settings(
            tmp_path,
            database.name,
            distance=2,
            direction=RunningDirections.FORWARD,
        )
        backward_two = _settings(
            tmp_path,
            database.name,
            distance=2,
            direction=RunningDirections.BACKWARD,
        )

        await run_migrate(forward_two)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "4",
            "5",
            "6",
            "7",
        }

        await run_migrate(forward_two)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }

        await run_migrate(forward_two)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }

        await run_migrate(backward_two)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "4",
            "5",
            "6",
            "7",
        }

        await run_migrate(backward_two)
        assert await _titles(database) == {"1", "2", "3", "4", "5", "6", "7"}
        assert await _current_log_name(database) == "root"

        await run_migrate(backward_two)
        assert await _titles(database) == {"1", "2", "3", "4", "5", "6", "7"}
        assert await _current_log_name(database) == "root"


async def test_forward_and_backward_with_distance_exceeding_file_count(
    tmp_path: Path,
) -> None:
    _write_reversible_suite(tmp_path)
    async with scratch_database("mig_step10") as database:
        await _seed_seven_notes(database)
        forward_ten = _settings(
            tmp_path,
            database.name,
            distance=10,
            direction=RunningDirections.FORWARD,
        )
        backward_ten = _settings(
            tmp_path,
            database.name,
            distance=10,
            direction=RunningDirections.BACKWARD,
        )

        await run_migrate(forward_ten)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }

        await run_migrate(forward_ten)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }

        await run_migrate(backward_ten)
        assert await _titles(database) == {"1", "2", "3", "4", "5", "6", "7"}
        assert await _current_log_name(database) == "root"

        await run_migrate(backward_ten)
        assert await _titles(database) == {"1", "2", "3", "4", "5", "6", "7"}
        assert await _current_log_name(database) == "root"


async def test_forward_and_backward_with_default_distance_zero(
    tmp_path: Path,
) -> None:
    _write_reversible_suite(tmp_path)
    async with scratch_database("mig_step0") as database:
        await _seed_seven_notes(database)
        forward_all = _settings(
            tmp_path, database.name, direction=RunningDirections.FORWARD
        )
        backward_all = _settings(
            tmp_path, database.name, direction=RunningDirections.BACKWARD
        )

        await run_migrate(forward_all)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }

        await run_migrate(forward_all)
        assert await _titles(database) == {
            "one",
            "two",
            "3",
            "four",
            "five",
            "six",
            "seven",
        }

        await run_migrate(backward_all)
        assert await _titles(database) == {"1", "2", "3", "4", "5", "6", "7"}
        assert await _current_log_name(database) == "root"

        await run_migrate(backward_all)
        assert await _titles(database) == {"1", "2", "3", "4", "5", "6", "7"}
        assert await _current_log_name(database) == "root"

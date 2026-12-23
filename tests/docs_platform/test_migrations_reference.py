"""The examples of contracts/reference/platform.md, run for real (#944).

Each example of the reference for `iterative_migration`, `free_fall_migration`,
`MigrationSettings`, `run_migrate` and `TimeSeriesConfig` is in this file as it
stands in the reference, and the test asserts the result the reference promises.
Every test works in its own database `beanie_ref_...`, dropped at the end.
"""

import os
from pathlib import Path

import pytest

from beanie.exceptions._migrations import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations._models import RunningDirections
from beanie.settings import Granularity, TimeSeriesConfig
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import run_python_json

ITERATIVE_FILE = """
from beanie import Document
from beanie.migrations import iterative_migration


class OldNote(Document):
    name: str

    class Settings:
        name = "notes"


class Note(Document):
    title: str

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration(batch_size=1000)
    async def name_to_title(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.title = input_document.name


class Backward:
    @iterative_migration()
    async def title_to_name(
        self, input_document: Note, output_document: OldNote
    ):
        output_document.name = input_document.title
"""

FREE_FALL_FILE = """
from beanie import Document
from beanie.migrations import free_fall_migration


class Note(Document):
    title: str

    class Settings:
        name = "notes"


class Forward:
    @free_fall_migration(document_models=[Note])
    async def rename_field(self, session):
        await Note.get_pymongo_collection().update_many(
            {}, {"$rename": {"name": "title"}}, session=session
        )


class Backward:
    @free_fall_migration(document_models=[Note])
    async def rename_back(self, session):
        await Note.get_pymongo_collection().update_many(
            {}, {"$rename": {"title": "name"}}, session=session
        )
"""


@pytest.fixture
async def folder_and_database(cli, tmp_path):
    name = unique_database_name("ref")
    yield tmp_path, cli[name]
    await cli.drop_database(name)


def _settings(folder: Path, database, **more) -> MigrationSettings:
    return MigrationSettings(
        connection_string=server_dsn(),
        database=database.name,
        out=str(folder),
        use_transaction=False,
        **more,
    )


async def test_iterative_migration_example(folder_and_database):
    folder, database = folder_and_database
    (folder / "20260101000000_name_to_title.py").write_text(ITERATIVE_FILE)
    await database["notes"].insert_many([{"name": str(i)} for i in range(5)])

    await run_migrate(_settings(folder, database))
    rows = await database["notes"].find({}).to_list()
    assert sorted(row["title"] for row in rows) == ["0", "1", "2", "3", "4"]
    assert all("name" not in row for row in rows)

    await run_migrate(
        _settings(folder, database, direction=RunningDirections.BACKWARD)
    )
    rows = await database["notes"].find({}).to_list()
    assert sorted(row["name"] for row in rows) == ["0", "1", "2", "3", "4"]
    assert all("title" not in row for row in rows)


async def test_free_fall_migration_example(folder_and_database):
    folder, database = folder_and_database
    (folder / "20260101000000_rename_field.py").write_text(FREE_FALL_FILE)
    await database["notes"].insert_many([{"name": "a"}, {"name": "b"}])

    await run_migrate(_settings(folder, database))
    rows = await database["notes"].find({}).to_list()
    assert sorted(row["title"] for row in rows) == ["a", "b"]

    await run_migrate(
        _settings(folder, database, direction=RunningDirections.BACKWARD)
    )
    rows = await database["notes"].find({}).to_list()
    assert sorted(row["name"] for row in rows) == ["a", "b"]


async def test_the_migration_log_marks_the_applied_file(folder_and_database):
    folder, database = folder_and_database
    (folder / "20260101000000_rename_field.py").write_text(FREE_FALL_FILE)
    await database["notes"].insert_many([{"name": "a"}])
    await run_migrate(_settings(folder, database))
    log = await database["migrations_log"].find({}).to_list()
    assert [row["name"] for row in log] == ["20260101000000_rename_field.py"]
    assert [row["is_current"] for row in log] == [True]


def _child_env(**extra: str) -> dict[str, str]:
    """The environment of a child process: no BEANIE_* variable of the test
    run, only the ones given."""
    kept = {k: v for k, v in os.environ.items() if not k.startswith("BEANIE_")}
    return {**kept, **extra}


def _in_empty_folder(code: str, folder: Path, **variables: str) -> object:
    """Run `code` in a child process whose folder is `folder` (so no
    pyproject.toml of the repository is read) and print its JSON answer."""
    return run_python_json(
        code, cwd=folder, env=_child_env(**variables), timeout=120
    )


def test_settings_error_names_the_option_the_variable_and_the_key(tmp_path):
    code = """
import json
from beanie.exceptions._migrations import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings(database="shop", out="migrations")
except MigrationSettingsError as error:
    print(json.dumps(str(error)))
"""
    text = _in_empty_folder(code, tmp_path)
    assert "connection_string is not set" in text
    assert "--connection-string" in text
    assert "BEANIE_URI" in text
    assert "[tool.beanie.migrations]" in text


def test_a_value_of_the_constructor_wins_over_the_environment(tmp_path):
    code = f"""
import json
from beanie.executors.migrate import MigrationSettings

dsn = {server_dsn()!r}
implicit = MigrationSettings(connection_string=dsn, database="d", out="m")
explicit = MigrationSettings(
    connection_string=dsn,
    database="d",
    out="m",
    distance=0,
    use_transaction=True,
)
print(json.dumps([implicit.distance, explicit.distance, explicit.use_transaction]))
"""
    implicit, distance, transaction = _in_empty_folder(
        code, tmp_path, BEANIE_DISTANCE="3", BEANIE_USE_TRANSACTION="off"
    )
    assert implicit == 3
    assert distance == 0
    assert transaction is True


def test_a_wrong_word_for_a_flag_is_refused(tmp_path):
    code = f"""
import json
from beanie.exceptions._migrations import MigrationSettingsError
from beanie.executors.migrate import MigrationSettings

try:
    MigrationSettings(
        connection_string={server_dsn()!r}, database="d", out="m"
    )
except MigrationSettingsError as error:
    print(json.dumps(str(error)))
"""
    text = _in_empty_folder(
        code, tmp_path, BEANIE_ALLOW_INDEX_DROPPING="maybe"
    )
    assert "must be true or false" in text


def test_timeseries_config_builds_the_options_of_the_collection():
    config = TimeSeriesConfig(
        time_field="ts", meta_field="sensor", granularity=Granularity.SECONDS
    )
    assert config.build_query("readings") == {
        "name": "readings",
        "timeseries": {
            "timeField": "ts",
            "metaField": "sensor",
            "granularity": "seconds",
        },
    }


def test_timeseries_config_keeps_zero_and_adds_the_expiry():
    config = TimeSeriesConfig(
        time_field="ts", bucket_rounding_seconds=0, expire_after_seconds=60
    )
    query = config.build_query("readings")
    assert query["timeseries"]["bucketRoundingSeconds"] == 0
    assert query["expireAfterSeconds"] == 60


def test_granularity_members():
    assert [member.value for member in Granularity] == [
        "seconds",
        "minutes",
        "hours",
    ]


async def test_a_wrong_distance_and_direction_are_refused_by_run_migrate(
    tmp_path,
):
    with pytest.raises(MigrationSettingsError, match="got -1"):
        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=unique_database_name("ref"),
                out=str(tmp_path),
                distance=-1,
            )
        )
    with pytest.raises(MigrationSettingsError, match="FORWARD and BACKWARD"):
        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=unique_database_name("ref"),
                out=str(tmp_path),
                direction="SIDEWAYS",
            )
        )


def test_the_granularity_in_the_options_equals_its_text():
    query = TimeSeriesConfig(
        time_field="ts", granularity=Granularity.HOURS
    ).build_query("c")
    assert query["timeseries"]["granularity"] == "hours"
    assert isinstance(query["timeseries"]["granularity"], Granularity)

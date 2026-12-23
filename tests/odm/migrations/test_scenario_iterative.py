"""Scenario tests for iterative migrations through the public API (M01)."""

from pathlib import Path

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.enums import InspectionStatuses
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import RunningDirections
from beanie.testing import reset
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.scenario


class TagPart(BaseModel):
    color: str
    name: str


class OldNote(Document):
    name: str
    tag: TagPart

    class Settings:
        name = "notes"


class Note(Document):
    title: str
    tag: TagPart

    class Settings:
        name = "notes"


RENAME_MIGRATION = """
from pydantic import BaseModel

from beanie import Document
from beanie.migrations import iterative_migration


class Tag(BaseModel):
    color: str
    name: str


class OldNote(Document):
    name: str
    tag: Tag

    class Settings:
        name = "notes"


class Note(Document):
    title: str
    tag: Tag

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration()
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


async def _inspect(database, model: type[Document]) -> InspectionStatuses:
    reset()
    try:
        await init_on(database, model, skip_indexes=True)
        result = await model.beanie_model.inspect_collection()
        return result.status
    finally:
        reset()


def _settings(folder: Path, database_name: str, **extra) -> MigrationSettings:
    return MigrationSettings(
        connection_string=server_dsn(),
        database=database_name,
        out=str(folder),
        use_transaction=False,
        **extra,
    )


async def test_iterative_top_level_field_rename_forward_and_backward(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_rename_name_to_title.py").write_text(
        RENAME_MIGRATION
    )
    async with scratch_database("mig_iter") as database:
        await database["notes"].insert_many(
            [
                {"name": str(index), "tag": {"color": "red", "name": "test"}}
                for index in range(10)
            ]
        )

        await run_migrate(_settings(tmp_path, database.name))

        forward_rows = await database["notes"].find({}).to_list()
        assert len(forward_rows) == 10
        assert {row["title"] for row in forward_rows} == {
            str(index) for index in range(10)
        }
        assert all("name" not in row for row in forward_rows)
        assert all(
            row["tag"] == {"color": "red", "name": "test"}
            for row in forward_rows
        )
        assert await _inspect(database, Note) == InspectionStatuses.OK

        await run_migrate(
            _settings(
                tmp_path, database.name, direction=RunningDirections.BACKWARD
            )
        )

        backward_rows = await database["notes"].find({}).to_list()
        assert len(backward_rows) == 10
        assert {row["name"] for row in backward_rows} == {
            str(index) for index in range(10)
        }
        assert all("title" not in row for row in backward_rows)
        assert all(
            row["tag"] == {"color": "red", "name": "test"}
            for row in backward_rows
        )
        assert await _inspect(database, OldNote) == InspectionStatuses.OK

"""Feature tests for iterative migration data transformations (M02-M05)."""

from pathlib import Path

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.enums import InspectionStatuses
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import RunningDirections
from beanie.testing import reset
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.feature


class TagPart(BaseModel):
    color: str
    name: str


class RenamedTagPart(BaseModel):
    color: str
    title: str


class Note(Document):
    title: str
    tag: TagPart

    class Settings:
        name = "notes"


class NoteWithRenamedTag(Document):
    title: str
    tag: RenamedTagPart

    class Settings:
        name = "notes"


class FlatTagNote(Document):
    title: str
    tag_name: str
    tag_color: str

    class Settings:
        name = "notes"


CONDITIONAL_VALUE_MIGRATION = """
from pydantic import BaseModel

from beanie import Document
from beanie.migrations import iterative_migration


class Tag(BaseModel):
    color: str
    name: str


class Note(Document):
    title: str
    tag: Tag

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration()
    async def five_to_word(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == "5":
            output_document.title = "five"


class Backward:
    @iterative_migration()
    async def word_to_five(
        self, input_document: Note, output_document: Note
    ):
        if input_document.title == "five":
            output_document.title = "5"
"""


NESTED_RENAME_MIGRATION = """
from pydantic import BaseModel

from beanie import Document
from beanie.migrations import iterative_migration


class OldTag(BaseModel):
    color: str
    name: str


class Tag(BaseModel):
    color: str
    title: str


class OldNote(Document):
    title: str
    tag: OldTag

    class Settings:
        name = "notes"


class Note(Document):
    title: str
    tag: Tag

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration()
    async def rename_tag_field(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.tag = Tag(
            color=input_document.tag.color, title=input_document.tag.name
        )


class Backward:
    @iterative_migration()
    async def restore_tag_field(
        self, input_document: Note, output_document: OldNote
    ):
        output_document.tag = OldTag(
            color=input_document.tag.color, name=input_document.tag.title
        )
"""


NESTED_VALUE_UPDATE_MIGRATION = """
from pydantic import BaseModel

from beanie import Document
from beanie.migrations import iterative_migration


class Tag(BaseModel):
    color: str
    name: str


class Note(Document):
    title: str
    tag: Tag

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration()
    async def recolor_to_blue(
        self, input_document: Note, output_document: Note
    ):
        output_document.tag = Tag(color="blue", name=input_document.tag.name)


class Backward:
    @iterative_migration()
    async def recolor_to_red(
        self, input_document: Note, output_document: Note
    ):
        output_document.tag = Tag(color="red", name=input_document.tag.name)
"""


PACK_UNPACK_MIGRATION = """
from pydantic import BaseModel

from beanie import Document
from beanie.migrations import iterative_migration


class Tag(BaseModel):
    color: str
    name: str


class OldNote(Document):
    title: str
    tag_name: str
    tag_color: str

    class Settings:
        name = "notes"


class Note(Document):
    title: str
    tag: Tag

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration()
    async def pack_tag(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.tag = Tag(
            name=input_document.tag_name, color=input_document.tag_color
        )


class Backward:
    @iterative_migration()
    async def unpack_tag(
        self, input_document: Note, output_document: OldNote
    ):
        output_document.tag_name = input_document.tag.name
        output_document.tag_color = input_document.tag.color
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


async def test_conditional_value_change_on_same_model(tmp_path: Path) -> None:
    (tmp_path / "20240101000000_conditional_title.py").write_text(
        CONDITIONAL_VALUE_MIGRATION
    )
    async with scratch_database("mig_cond") as database:
        await database["notes"].insert_many(
            [
                {"title": str(index), "tag": {"color": "red", "name": "test"}}
                for index in range(10)
            ]
        )

        await run_migrate(_settings(tmp_path, database.name))

        assert await database["notes"].find_one({"title": "five"}) is not None
        assert await database["notes"].find_one({"title": "5"}) is None
        forward_rows = await database["notes"].find({}).to_list()
        expected_forward = {
            str(index) for index in range(10) if index != 5
        } | {"five"}
        assert {row["title"] for row in forward_rows} == expected_forward
        assert await _inspect(database, Note) == InspectionStatuses.OK

        await run_migrate(
            _settings(
                tmp_path, database.name, direction=RunningDirections.BACKWARD
            )
        )

        assert await database["notes"].find_one({"title": "5"}) is not None
        assert await database["notes"].find_one({"title": "five"}) is None
        backward_rows = await database["notes"].find({}).to_list()
        assert {row["title"] for row in backward_rows} == {
            str(index) for index in range(10)
        }
        assert await _inspect(database, Note) == InspectionStatuses.OK


async def test_nested_model_field_rename_with_whole_model_assignment(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_nested_rename.py").write_text(
        NESTED_RENAME_MIGRATION
    )
    async with scratch_database("mig_nested_ren") as database:
        await database["notes"].insert_many(
            [
                {"title": str(index), "tag": {"color": "red", "name": "test"}}
                for index in range(10)
            ]
        )

        await run_migrate(_settings(tmp_path, database.name))

        forward_rows = await database["notes"].find({}).to_list()
        assert len(forward_rows) == 10
        assert {row["title"] for row in forward_rows} == {
            str(index) for index in range(10)
        }
        assert all(
            row["tag"] == {"color": "red", "title": "test"}
            for row in forward_rows
        )
        assert all("name" not in row["tag"] for row in forward_rows)
        assert (
            await _inspect(database, NoteWithRenamedTag)
            == InspectionStatuses.OK
        )

        await run_migrate(
            _settings(
                tmp_path, database.name, direction=RunningDirections.BACKWARD
            )
        )

        backward_rows = await database["notes"].find({}).to_list()
        assert len(backward_rows) == 10
        assert all(
            row["tag"] == {"color": "red", "name": "test"}
            for row in backward_rows
        )
        assert await _inspect(database, Note) == InspectionStatuses.OK


async def test_nested_model_value_update_on_same_model(tmp_path: Path) -> None:
    (tmp_path / "20240101000000_nested_update.py").write_text(
        NESTED_VALUE_UPDATE_MIGRATION
    )
    async with scratch_database("mig_nested_upd") as database:
        await database["notes"].insert_many(
            [
                {"title": str(index), "tag": {"color": "red", "name": "test"}}
                for index in range(10)
            ]
        )

        await run_migrate(_settings(tmp_path, database.name))

        forward_rows = await database["notes"].find({}).to_list()
        assert len(forward_rows) == 10
        assert all(
            row["tag"] == {"color": "blue", "name": "test"}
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
        assert all(
            row["tag"] == {"color": "red", "name": "test"}
            for row in backward_rows
        )
        assert await _inspect(database, Note) == InspectionStatuses.OK


async def test_pack_flat_fields_into_nested_model_and_unpack_back(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_pack_unpack.py").write_text(
        PACK_UNPACK_MIGRATION
    )
    async with scratch_database("mig_pack") as database:
        await database["notes"].insert_many(
            [
                {
                    "title": str(index),
                    "tag_name": "test",
                    "tag_color": "red",
                }
                for index in range(10)
            ]
        )

        await run_migrate(_settings(tmp_path, database.name))

        forward_rows = await database["notes"].find({}).to_list()
        assert len(forward_rows) == 10
        assert all(
            row["tag"] == {"name": "test", "color": "red"}
            for row in forward_rows
        )
        assert all(
            "tag_name" not in row and "tag_color" not in row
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
        assert all(
            row["tag_name"] == "test" and row["tag_color"] == "red"
            for row in backward_rows
        )
        assert all("tag" not in row for row in backward_rows)
        assert await _inspect(database, FlatTagNote) == InspectionStatuses.OK

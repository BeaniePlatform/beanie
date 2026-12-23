"""Feature tests for failed migration rollback with and without transactions (M06-M07)."""

from pathlib import Path
from typing import Annotated

import pytest
from pydantic import BaseModel
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie._odm.enums import InspectionStatuses
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.fields import Indexed
from beanie.testing import reset
from tests.support.database import (
    init_on,
    require_replica_set,
    scratch_database,
    server_dsn,
)

pytestmark = pytest.mark.feature


class TagPart(BaseModel):
    color: str
    name: str


class OldNote(Document):
    name: Annotated[str, Indexed(unique=True)]
    tag: TagPart

    class Settings:
        name = "notes"


BREAKING_MIGRATION = """
from typing import Annotated

from pydantic import BaseModel

from beanie import Document
from beanie.fields import Indexed
from beanie.migrations import iterative_migration


class Tag(BaseModel):
    color: str
    name: str


class OldNote(Document):
    name: Annotated[str, Indexed(unique=True)]
    tag: Tag

    class Settings:
        name = "notes"


class Note(Document):
    name: Annotated[str, Indexed(unique=True)]
    title: str
    tag: Tag

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration(batch_size=2)
    async def duplicate_key_later_batch(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.title = input_document.name
        if output_document.title > "5":
            output_document.name = "5"
"""


async def _seed_notes(database) -> None:
    reset()
    try:
        await init_on(database, OldNote)
        await OldNote.insert_many(
            [
                OldNote(name=str(index), tag=TagPart(color="red", name="test"))
                for index in range(10)
            ]
        )
    finally:
        reset()


@pytest.mark.replica_set
async def test_failing_iterative_migration_rolls_back_in_transaction(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_break.py").write_text(BREAKING_MIGRATION)
    async with scratch_database("mig_tx_fail") as database:
        await require_replica_set(database.client)
        await _seed_notes(database)

        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(tmp_path),
            use_transaction=True,
        )
        with pytest.raises(BulkWriteError):
            await run_migrate(settings)

        rows = await database["notes"].find({}).to_list()
        assert len(rows) == 10
        assert {row["name"] for row in rows} == {
            str(index) for index in range(10)
        }
        assert all("title" not in row for row in rows)
        assert (
            await database["migrations_log"].find_one({"is_current": True})
            is None
        )

        reset()
        try:
            await init_on(database, OldNote, skip_indexes=True)
            result = await OldNote.beanie_model.inspect_collection()
            assert result.status == InspectionStatuses.OK
        finally:
            reset()


async def test_failing_iterative_migration_without_transaction_keeps_earlier_batches(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_break.py").write_text(BREAKING_MIGRATION)
    async with scratch_database("mig_notx_fail") as database:
        await _seed_notes(database)

        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(tmp_path),
            use_transaction=False,
        )
        with pytest.raises(BulkWriteError):
            await run_migrate(settings)

        rows = await database["notes"].find({}).to_list()
        assert len(rows) == 10
        assert any("title" in row for row in rows)
        assert (
            await database["migrations_log"].find_one({"is_current": True})
            is None
        )

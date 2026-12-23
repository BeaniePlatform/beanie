"""Feature integration tests for @iterative_migration: cache invalidation,
RowGateway bulk writes and revisions, StoredFile preservation, and sequential
batch execution with and without transactions."""

import asyncio
from pathlib import Path
from typing import Annotated

import pytest
from bson import ObjectId

from beanie import Document
from beanie._odm.revision import revision_key_of
from beanie.exceptions import RevisionConflictError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.fields import FileRule, StoredFile
from beanie.migrations import RunningDirections, iterative_migration
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import RunningMode
from beanie.migrations._runner import MigrationNode
from tests.support.commands import CommandLog
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    scratch_database,
    server_dsn,
)

pytestmark = pytest.mark.feature


class CachedNote(Document):
    label: str

    class Settings:
        use_cache = True


class RevisedItem(Document):
    label: str
    number: int = 0

    class Settings:
        name = "revised_items"
        use_revision = True


class MigratedScan(Document):
    name: str
    title: str
    scan: Annotated[StoredFile, FileRule(max_size=100)] = StoredFile()

    class Settings:
        name = "migrated_scans"


async def _upper_cached(
    input_document: CachedNote, output_document: CachedNote
) -> None:
    await asyncio.sleep(0)
    output_document.label = input_document.label.upper()


async def _upper_revised(
    input_document: RevisedItem, output_document: RevisedItem
) -> None:
    await asyncio.sleep(0)
    output_document.label = input_document.label.upper()


async def test_a_migration_into_a_cached_model_is_seen_by_the_next_read() -> (
    None
):
    async with init(CachedNote):
        await CachedNote(label="a").insert()
        assert [row.label for row in await CachedNote.find().to_list()] == [
            "a"
        ]
        # Second read comes from the model cache.
        assert [row.label for row in await CachedNote.find().to_list()] == [
            "a"
        ]
        await iterative_migration()(_upper_cached).run(session=None)
        assert [row.label for row in await CachedNote.find().to_list()] == [
            "A"
        ]


async def test_the_batch_is_written_as_a_bulk_update_with_new_revisions() -> (
    None
):
    log = CommandLog()
    async with scratch_database("it_gateway", listeners=[log]) as database:
        await init_on(database, RevisedItem)
        stale_first = await RevisedItem(label="a", number=1).insert()
        await RevisedItem(label="b", number=2).insert()

        rev_key = revision_key_of(RevisedItem)
        collection = database["revised_items"]
        before = {
            row["number"]: row[rev_key] async for row in collection.find({})
        }
        assert len(before) == 2

        log.clear()
        await iterative_migration()(_upper_revised).run(session=None)

        update_cmds = [
            cmd for cmd in log.commands if cmd.get("update") == "revised_items"
        ]
        assert len(update_cmds) == 1
        assert len(update_cmds[0]["updates"]) == 2

        rows = {
            row.number: row.label for row in await RevisedItem.find().to_list()
        }
        assert rows == {1: "A", 2: "B"}

        after = {
            row["number"]: row[rev_key] async for row in collection.find({})
        }
        assert set(after) == set(before)
        assert all(
            after[num] is not None and after[num] != before[num]
            for num in before
        )

        stale_first.label = "stale"
        with pytest.raises(RevisionConflictError):
            await stale_first.save()


async def test_the_file_data_survives_an_iterative_migration(
    tmp_path: Path,
) -> None:
    script = """
from typing import Annotated

from beanie import Document
from beanie.fields import FileRule, StoredFile
from beanie.migrations import iterative_migration


class OldScan(Document):
    name: str
    scan: Annotated[StoredFile, FileRule(max_size=100)] = StoredFile()

    class Settings:
        name = "migrated_scans"


class NewScan(Document):
    name: str
    title: str
    scan: Annotated[StoredFile, FileRule(max_size=100)] = StoredFile()

    class Settings:
        name = "migrated_scans"


class Forward:
    @iterative_migration(batch_size=10)
    async def add_title(
        self, input_document: OldScan, output_document: NewScan
    ) -> None:
        output_document.title = input_document.name.upper()
"""
    (tmp_path / "20240101000000_scans.py").write_text(script)
    file_id = ObjectId()

    async with scratch_database("it_file_doc") as database:
        await database["migrated_scans"].insert_one(
            {
                "name": "ann",
                "scan": {
                    "id": file_id,
                    "filename": "a.png",
                    "content_type": "image/png",
                    "size": 3,
                },
            }
        )
        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                use_transaction=False,
            )
        )
        await init_on(database, MigratedScan)
        migrated = await MigratedScan.find_one(MigratedScan.name == "ann")
        assert migrated is not None
        assert migrated.title == "ANN"
        assert migrated.scan.id == file_id
        assert migrated.scan.size == 3
        assert migrated.scan.content_type == "image/png"


BATCH_SCRIPT = """
from pydantic import BaseModel

from beanie import Document
from beanie.migrations import iterative_migration


class TagPart(BaseModel):
    color: str
    name: str


class OldNote(Document):
    name: str
    tag: TagPart

    class Settings:
        name = "notes"


class Note(Document):
    name: str
    title: str
    tag: TagPart

    class Settings:
        name = "notes"


class Forward:
    @iterative_migration(batch_size=2)
    async def add_title(
        self, input_document: OldNote, output_document: Note
    ) -> None:
        output_document.title = input_document.name
"""


async def test_batches_are_written_one_after_the_other(tmp_path: Path) -> None:
    (tmp_path / "20240101000000_batches.py").write_text(BATCH_SCRIPT)
    log = CommandLog()
    async with scratch_database("it_seq_batch", listeners=[log]) as database:
        await database["notes"].insert_many(
            [
                {"name": str(i), "tag": {"name": "test", "color": "red"}}
                for i in range(7)
            ]
        )
        context = MigrationContext(client=database.client, database=database)
        root = await MigrationNode.build(tmp_path, context)
        log.clear()
        await root.run(
            mode=RunningMode(direction=RunningDirections.FORWARD, distance=0),
            allow_index_dropping=False,
            use_transaction=False,
        )

        note_updates = [
            cmd for cmd in log.commands if cmd.get("update") == "notes"
        ]
        assert [len(cmd["updates"]) for cmd in note_updates] == [2, 2, 2, 1]
        titles = {doc["title"] async for doc in database["notes"].find({})}
        assert titles == {str(i) for i in range(7)}


@pytest.mark.replica_set
async def test_more_than_one_batch_inside_a_transaction(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_batches.py").write_text(BATCH_SCRIPT)
    log = CommandLog()
    async with scratch_database("it_tx_batch", listeners=[log]) as database:
        await require_replica_set(database.client)
        await database["notes"].insert_many(
            [
                {"name": str(i), "tag": {"name": "test", "color": "red"}}
                for i in range(7)
            ]
        )
        context = MigrationContext(client=database.client, database=database)
        root = await MigrationNode.build(tmp_path, context)
        log.clear()
        await root.run(
            mode=RunningMode(direction=RunningDirections.FORWARD, distance=0),
            allow_index_dropping=False,
            use_transaction=True,
        )

        note_updates = [
            cmd for cmd in log.commands if cmd.get("update") == "notes"
        ]
        assert [len(cmd["updates"]) for cmd in note_updates] == [2, 2, 2, 1]
        txn_numbers = {cmd.get("txnNumber") for cmd in note_updates}
        assert len(txn_numbers) == 1
        assert None not in txn_numbers
        session_ids = {cmd["lsid"]["id"] for cmd in note_updates}
        assert len(session_ids) == 1
        titles = {doc["title"] async for doc in database["notes"].find({})}
        assert titles == {str(i) for i in range(7)}

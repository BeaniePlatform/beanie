"""Feature tests for index preservation and dropping during migrations (M15, M16)."""

from pathlib import Path

import pytest

from beanie import Document
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import RunningDirections
from beanie.testing import reset
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.feature


class IndexedNote(Document):
    title: str

    class Settings:
        name = "notes"
        indexes = ["title"]


DROP_INDEX_MIGRATION = """
from beanie import Document
from beanie.migrations import iterative_migration


class OldNote(Document):
    title: str

    class Settings:
        name = "notes"
        indexes = ["title"]


class Note(Document):
    title: str

    class Settings:
        name = "notes"
        indexes = ["_id"]


class Forward:
    @iterative_migration()
    async def keep_rows(
        self, input_document: OldNote, output_document: Note
    ):
        pass
"""


async def _seed_indexed_notes(database) -> None:
    reset()
    try:
        await init_on(database, IndexedNote)
        await IndexedNote.insert_many(
            [IndexedNote(title=str(index)) for index in range(10)]
        )
    finally:
        reset()


@pytest.mark.parametrize("allow_index_dropping", [None, False])
async def test_index_preserved_by_default_and_when_allow_index_dropping_false(
    tmp_path: Path, allow_index_dropping: bool | None
) -> None:
    (tmp_path / "20240101000000_keep_index.py").write_text(
        DROP_INDEX_MIGRATION
    )
    async with scratch_database("mig_idx_keep") as database:
        await _seed_indexed_notes(database)

        extra = (
            {}
            if allow_index_dropping is None
            else {"allow_index_dropping": allow_index_dropping}
        )
        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                use_transaction=False,
                **extra,
            )
        )

        index_info = await database["notes"].index_information()
        assert set(index_info) == {"_id_", "title_1"}
        assert index_info["title_1"]["key"] == [("title", 1)]


ROUND_TRIP_INDEX_MIGRATION = """
from beanie import Document
from beanie.migrations import iterative_migration


class OldNote(Document):
    old_code: str

    class Settings:
        name = "notes"
        indexes = ["old_code"]


class Note(Document):
    new_code: str

    class Settings:
        name = "notes"
        indexes = ["new_code"]


class Forward:
    @iterative_migration()
    async def rename_code(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.new_code = input_document.old_code


class Backward:
    @iterative_migration()
    async def restore_code(
        self, input_document: Note, output_document: OldNote
    ):
        output_document.old_code = input_document.new_code
"""


EXTRA_COLLECTION_INDEX_MIGRATION = """
from beanie import Document
from beanie.migrations import iterative_migration


class AuditEntry(Document):
    label: str

    class Settings:
        name = "audit_entries"
        indexes = ["label"]


class OldNote(Document):
    title: str

    class Settings:
        name = "notes"
        indexes = ["title"]


class Note(Document):
    title: str
    slug: str = ""

    class Settings:
        name = "notes"
        indexes = ["slug"]


class Forward:
    @iterative_migration(document_models=[AuditEntry])
    async def add_slug(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.slug = input_document.title.lower()
"""


async def test_allow_index_dropping_drops_input_model_and_extra_indexes(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_drop_index.py").write_text(
        DROP_INDEX_MIGRATION
    )
    async with scratch_database("mig_idx_drop") as database:
        await _seed_indexed_notes(database)
        await database["notes"].create_index("extra_field")
        assert set(await database["notes"].index_information()) == {
            "_id_",
            "title_1",
            "extra_field_1",
        }

        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                use_transaction=False,
                allow_index_dropping=True,
            )
        )

        index_info = await database["notes"].index_information()
        assert set(index_info) == {"_id_"}
        assert await database["notes"].count_documents({}) == 10


async def test_allow_index_dropping_forward_and_backward_uses_only_output_model_indexes(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_round_trip.py").write_text(
        ROUND_TRIP_INDEX_MIGRATION
    )
    async with scratch_database("mig_idx_rt") as database:
        await database["notes"].insert_many(
            [{"old_code": f"code-{index}"} for index in range(3)]
        )
        await database["notes"].create_index("old_code")
        await database["notes"].create_index("stale_app_index")

        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                use_transaction=False,
                allow_index_dropping=True,
            )
        )

        forward_indexes = await database["notes"].index_information()
        assert set(forward_indexes) == {"_id_", "new_code_1"}
        assert forward_indexes["new_code_1"]["key"] == [("new_code", 1)]

        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                direction=RunningDirections.BACKWARD,
                use_transaction=False,
                allow_index_dropping=True,
            )
        )

        backward_indexes = await database["notes"].index_information()
        assert set(backward_indexes) == {"_id_", "old_code_1"}
        assert backward_indexes["old_code_1"]["key"] == [("old_code", 1)]


async def test_allow_index_dropping_with_extra_model_keeps_extra_collection_indexes(
    tmp_path: Path,
) -> None:
    (tmp_path / "20240101000000_extra_col.py").write_text(
        EXTRA_COLLECTION_INDEX_MIGRATION
    )
    async with scratch_database("mig_idx_extra") as database:
        await _seed_indexed_notes(database)
        await database["audit_entries"].insert_one({"label": "init"})
        await database["audit_entries"].create_index("obsolete")

        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(tmp_path),
                use_transaction=False,
                allow_index_dropping=True,
            )
        )

        notes_indexes = await database["notes"].index_information()
        assert set(notes_indexes) == {"_id_", "slug_1"}
        audit_indexes = await database["audit_entries"].index_information()
        assert set(audit_indexes) == {"_id_", "label_1"}

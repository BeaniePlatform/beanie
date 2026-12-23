"""Scenario tests for free-fall migrations through the public API (M13-M14)."""

from pathlib import Path

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.enums import InspectionStatuses
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import RunningDirections
from beanie.testing import reset
from tests.support.database import (
    init_on,
    require_replica_set,
    scratch_database,
    server_dsn,
)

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


FREE_FALL_MIGRATION = """
from pydantic import BaseModel

from beanie import Document
from beanie.migrations import free_fall_migration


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
    @free_fall_migration(document_models=[OldNote, Note])
    async def name_to_title(self, session):
        async for old in OldNote.find_all(session=session):
            await Note(id=old.id, title=old.name, tag=old.tag).replace(
                session=session
            )


class Backward:
    @free_fall_migration(document_models=[OldNote, Note])
    async def title_to_name(self, session):
        async for note in Note.find_all(session=session):
            await OldNote(id=note.id, name=note.title, tag=note.tag).replace(
                session=session
            )
"""


async def _inspect(database, model: type[Document]) -> InspectionStatuses:
    reset()
    try:
        await init_on(database, model, skip_indexes=True)
        result = await model.beanie_model.inspect_collection()
        return result.status
    finally:
        reset()


async def _run_free_fall_round_trip(
    tmp_path: Path, database, *, use_transaction: bool
) -> None:
    (tmp_path / "20240101000000_free_fall_rename.py").write_text(
        FREE_FALL_MIGRATION
    )
    await database["notes"].insert_many(
        [
            {"name": str(index), "tag": {"color": "red", "name": "test"}}
            for index in range(10)
        ]
    )

    await run_migrate(
        MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(tmp_path),
            use_transaction=use_transaction,
        )
    )

    forward_rows = await database["notes"].find({}).to_list()
    assert len(forward_rows) == 10
    assert {row["title"] for row in forward_rows} == {
        str(index) for index in range(10)
    }
    assert all("name" not in row for row in forward_rows)
    assert all(
        row["tag"] == {"color": "red", "name": "test"} for row in forward_rows
    )
    assert await _inspect(database, Note) == InspectionStatuses.OK

    await run_migrate(
        MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(tmp_path),
            direction=RunningDirections.BACKWARD,
            use_transaction=use_transaction,
        )
    )

    backward_rows = await database["notes"].find({}).to_list()
    assert len(backward_rows) == 10
    assert {row["name"] for row in backward_rows} == {
        str(index) for index in range(10)
    }
    assert all("title" not in row for row in backward_rows)
    assert all(
        row["tag"] == {"color": "red", "name": "test"} for row in backward_rows
    )
    assert await _inspect(database, OldNote) == InspectionStatuses.OK


@pytest.mark.replica_set
async def test_free_fall_migration_forward_and_backward_in_transaction(
    tmp_path: Path,
) -> None:
    async with scratch_database("mig_ff_tx") as database:
        await require_replica_set(database.client)
        await _run_free_fall_round_trip(
            tmp_path, database, use_transaction=True
        )


async def test_free_fall_migration_forward_and_backward_without_transaction(
    tmp_path: Path,
) -> None:
    async with scratch_database("mig_ff_notx") as database:
        await _run_free_fall_round_trip(
            tmp_path, database, use_transaction=False
        )


def _raw_pymongo_migration(database_name: str) -> str:
    return (
        "from beanie.migrations import free_fall_migration\n"
        "\n\n"
        "class Forward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def raw_update(self, session):\n"
        f"        collection = session.client[{database_name!r}]['raw_notes']\n"
        "        await collection.update_many(\n"
        "            {}, {'$set': {'status': 'migrated'}}, session=session\n"
        "        )\n"
        "\n\n"
        "class Backward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def raw_revert(self, session):\n"
        f"        collection = session.client[{database_name!r}]['raw_notes']\n"
        "        await collection.update_many(\n"
        "            {}, {'$set': {'status': 'original'}}, session=session\n"
        "        )\n"
    )


async def _run_empty_models_round_trip(
    tmp_path: Path, database, *, use_transaction: bool
) -> None:
    (tmp_path / "20240101000000_raw_free_fall.py").write_text(
        _raw_pymongo_migration(database.name), encoding="utf-8"
    )
    await database["raw_notes"].insert_many(
        [
            {"name": "alpha", "status": "original"},
            {"name": "beta", "status": "original"},
        ]
    )

    await run_migrate(
        MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(tmp_path),
            use_transaction=use_transaction,
        )
    )

    forward_rows = await database["raw_notes"].find({}).sort("name").to_list()
    assert [(row["name"], row["status"]) for row in forward_rows] == [
        ("alpha", "migrated"),
        ("beta", "migrated"),
    ]
    current_log = await database["migrations_log"].find_one(
        {"is_current": True}
    )
    assert current_log is not None
    assert current_log["name"] == "20240101000000_raw_free_fall.py"

    await run_migrate(
        MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(tmp_path),
            direction=RunningDirections.BACKWARD,
            use_transaction=use_transaction,
        )
    )

    backward_rows = await database["raw_notes"].find({}).sort("name").to_list()
    assert [(row["name"], row["status"]) for row in backward_rows] == [
        ("alpha", "original"),
        ("beta", "original"),
    ]


async def test_free_fall_migration_with_empty_document_models_without_transaction(
    tmp_path: Path,
) -> None:
    async with scratch_database("mig_ff_empty_notx") as database:
        await _run_empty_models_round_trip(
            tmp_path, database, use_transaction=False
        )


@pytest.mark.replica_set
async def test_free_fall_migration_with_empty_document_models_in_transaction(
    tmp_path: Path,
) -> None:
    async with scratch_database("mig_ff_empty_tx") as database:
        await require_replica_set(database.client)
        await _run_empty_models_round_trip(
            tmp_path, database, use_transaction=True
        )

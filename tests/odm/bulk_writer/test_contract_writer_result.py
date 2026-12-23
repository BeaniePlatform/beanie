"""Contract tests for `WriterResult`: unified write result across `insert_many`,
query updates, query deletes, document delete, `replace_one`, queued writes
returning `None`, unacknowledged writes, and driver result surface alignment."""

import dataclasses
import inspect
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.results import (
    BulkWriteResult,
    ClientBulkWriteResult,
    DeleteResult,
    InsertManyResult,
    UpdateResult,
)

from beanie import Document
from beanie.bulk import BulkWriter, WriterResult
from beanie.operators import Set
from tests.support.database import (
    init,
    init_on,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.contract


class Note(Document):
    score: int = 0


async def test_insert_many_gives_a_writer_result() -> None:
    async with init(Note):
        notes = [Note(score=1), Note(score=2)]
        result = await Note.insert_many(notes)
        assert isinstance(result, WriterResult)
        assert result.acknowledged is True
        assert result.inserted_ids == [n.id for n in notes]
        assert result.inserted_count == 2
        assert result.matched_count is None
        assert result.modified_count is None
        assert result.deleted_count is None
        assert result.upserted_id is None
        assert isinstance(result.raw, InsertManyResult)


async def test_a_query_update_gives_a_writer_result() -> None:
    async with init(Note):
        await Note.insert_many([Note(score=1), Note(score=1), Note(score=2)])
        result = await Note.find(Note.score == 1).update(Set({Note.score: 5}))
        assert isinstance(result, WriterResult)
        assert result.matched_count == 2
        assert result.modified_count == 2
        assert result.inserted_ids is None
        assert result.deleted_count is None
        assert result.upserted_id is None
        assert isinstance(result.raw, UpdateResult)
        assert result.raw_result == result.raw.raw_result


async def test_update_all_gives_a_writer_result() -> None:
    async with init(Note):
        await Note.insert_many([Note(score=1), Note(score=2)])
        result = await Note.update_all(Set({Note.score: 9}))
        assert isinstance(result, WriterResult)
        assert result.modified_count == 2
        assert isinstance(result.raw, UpdateResult)


async def test_find_one_update_gives_a_writer_result() -> None:
    async with init(Note):
        await Note.insert_many([Note(score=1)])
        result = await Note.find_one(Note.score == 1).update(
            Set({Note.score: 3})
        )
        assert isinstance(result, WriterResult)
        assert result.modified_count == 1


async def test_an_upsert_reports_the_upserted_id() -> None:
    async with init(Note):
        result = await Note.find_one(Note.score == 77).update(
            Set({Note.score: 78}), upsert=True
        )
        assert isinstance(result, WriterResult)
        assert result.upserted_id is not None
        assert result.upserted_count == 1
        assert result.matched_count == 0


async def test_a_query_delete_gives_a_writer_result() -> None:
    async with init(Note):
        await Note.insert_many([Note(score=1), Note(score=1), Note(score=2)])
        result = await Note.find(Note.score == 1).delete()
        assert isinstance(result, WriterResult)
        assert result.deleted_count == 2
        assert result.inserted_ids is None
        assert result.modified_count is None
        assert isinstance(result.raw, DeleteResult)


async def test_delete_all_gives_a_writer_result() -> None:
    async with init(Note):
        await Note.insert_many([Note(score=1), Note(score=2)])
        result = await Note.delete_all()
        assert isinstance(result, WriterResult)
        assert result.deleted_count == 2


async def test_the_delete_of_a_document_gives_a_writer_result() -> None:
    async with init(Note):
        note = await Note(score=1).insert()
        result = await note.delete()
        assert isinstance(result, WriterResult)
        assert result.deleted_count == 1


async def test_replace_one_gives_a_writer_result() -> None:
    async with init(Note):
        await Note.insert_many([Note(score=1)])
        result = await Note.find_one(Note.score == 1).replace_one(
            Note(score=4)
        )
        assert isinstance(result, WriterResult)
        assert result.modified_count == 1


async def test_a_queued_write_still_gives_none() -> None:
    async with init(Note):
        notes = [Note(score=1), Note(score=2)]
        async with BulkWriter() as writer:
            assert await Note.insert_many(notes, bulk_writer=writer) is None
            assert (
                await Note.find(Note.score == 1).update(
                    Set({Note.score: 3}), bulk_writer=writer
                )
                is None
            )
            assert (
                await Note.find(Note.score == 2).delete(bulk_writer=writer)
                is None
            )


def test_an_unacknowledged_write_has_no_counts_and_does_not_raise() -> None:
    raw_insert = InsertManyResult([1, 2], acknowledged=False)
    insert_result = WriterResult.from_insert_many(raw_insert)
    assert insert_result.acknowledged is False
    assert insert_result.inserted_count is None
    assert insert_result.raw is raw_insert

    raw_update = UpdateResult({"ok": 1}, acknowledged=False)
    update_result = WriterResult.from_update(raw_update)
    assert update_result.acknowledged is False
    assert update_result.matched_count is None
    assert update_result.modified_count is None

    raw_delete = DeleteResult({"ok": 1}, acknowledged=False)
    assert WriterResult.from_delete(raw_delete).deleted_count is None


# Public names on each driver result intentionally accessed via `raw`.
THROUGH_RAW: dict[str, set[str]] = {
    "InsertManyResult": set(),
    "UpdateResult": {"did_upsert"},
    "DeleteResult": set(),
    "BulkWriteResult": {"bulk_api_result"},
    "ClientBulkWriteResult": {
        "bulk_api_result",
        "delete_results",
        "has_verbose_results",
        "insert_results",
        "update_results",
    },
}


@pytest.mark.parametrize(
    "driver_class",
    [
        InsertManyResult,
        UpdateResult,
        DeleteResult,
        BulkWriteResult,
        ClientBulkWriteResult,
    ],
)
def test_every_public_name_of_a_driver_result_is_known_to_writer_result(
    driver_class: type[object],
) -> None:
    public = {name for name in dir(driver_class) if not name.startswith("_")}
    known = {f.name for f in dataclasses.fields(WriterResult)} | {
        name
        for name, member in inspect.getmembers(WriterResult)
        if isinstance(member, property)
    }
    missing = public - known - THROUGH_RAW[driver_class.__name__]
    assert not missing, f"{driver_class.__name__}: {sorted(missing)}"
    assert THROUGH_RAW[driver_class.__name__] <= public


async def test_a_write_without_acknowledgement_gives_acknowledged_false() -> (
    None
):
    db_name = unique_database_name("wr_unack")
    quiet: AsyncMongoClient[Any]
    async with AsyncMongoClient(server_dsn(), w=0) as quiet:
        try:
            await init_on(quiet[db_name], Note)
            many = await Note.insert_many([Note(score=1), Note(score=2)])
            assert isinstance(many, WriterResult)
            assert many.acknowledged is False
            assert many.inserted_count is None
            assert many.inserted_ids is not None
            assert len(many.inserted_ids) == 2

            updated = await Note.find(Note.score == 1).update(
                Set({Note.score: 3})
            )
            assert isinstance(updated, WriterResult)
            assert updated.acknowledged is False
            assert updated.modified_count is None

            deleted = await Note.find(Note.score == 3).delete()
            assert isinstance(deleted, WriterResult)
            assert deleted.acknowledged is False
            assert deleted.deleted_count is None
        finally:
            await quiet.drop_database(db_name)


def test_writer_result_docstring_has_no_internal_tracker_ids() -> None:
    doc = WriterResult.__doc__ or ""
    assert doc.strip()
    assert "BEANI-" not in doc
    assert "row 761" not in doc
    assert "Roman" not in doc

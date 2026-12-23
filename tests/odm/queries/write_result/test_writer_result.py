"""One result type for all writes: `WriterResult` has the names of the pymongo
results (acknowledged, inserted_count, inserted_ids, matched_count,
modified_count, deleted_count, upserted_id); what has no sense for the write is
None; `raw` is the result of the driver; a queued write still gives None."""

import dataclasses
import inspect

import pytest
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
from tests.support.database import init, init_with_client_options

pytestmark = pytest.mark.contract


class Note(Document):
    quantity: int = 0


@pytest.fixture
async def database():
    async with init(Note) as database:
        yield database


async def test_insert_many_gives_a_writer_result(database):
    notes = [Note(quantity=1), Note(quantity=2)]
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


async def test_a_query_update_gives_a_writer_result(database):
    await Note.insert_many(
        [Note(quantity=1), Note(quantity=1), Note(quantity=2)]
    )
    result = await Note.find(Note.quantity == 1).update(
        Set({Note.quantity: 5})
    )
    assert isinstance(result, WriterResult)
    assert result.matched_count == 2
    assert result.modified_count == 2
    assert result.inserted_ids is None
    assert result.deleted_count is None
    assert result.upserted_id is None
    assert isinstance(result.raw, UpdateResult)
    assert result.raw_result == result.raw.raw_result


async def test_update_all_gives_a_writer_result(database):
    await Note.insert_many([Note(quantity=1), Note(quantity=2)])
    result = await Note.update_all(Set({Note.quantity: 9}))
    assert isinstance(result, WriterResult)
    assert result.modified_count == 2
    assert isinstance(result.raw, UpdateResult)


async def test_find_one_update_gives_a_writer_result(database):
    await Note.insert_many([Note(quantity=1)])
    result = await Note.find_one(Note.quantity == 1).update(
        Set({Note.quantity: 3})
    )
    assert isinstance(result, WriterResult)
    assert result.modified_count == 1


async def test_an_upsert_reports_the_upserted_id(database):
    result = await Note.find_one(Note.quantity == 77).update(
        Set({Note.quantity: 78}), upsert=True
    )
    assert isinstance(result, WriterResult)
    assert result.upserted_id is not None
    assert result.upserted_count == 1
    assert result.matched_count == 0


async def test_a_query_delete_gives_a_writer_result(database):
    await Note.insert_many(
        [Note(quantity=1), Note(quantity=1), Note(quantity=2)]
    )
    result = await Note.find(Note.quantity == 1).delete()
    assert isinstance(result, WriterResult)
    assert result.deleted_count == 2
    assert result.inserted_ids is None
    assert result.modified_count is None
    assert isinstance(result.raw, DeleteResult)


async def test_delete_all_gives_a_writer_result(database):
    await Note.insert_many([Note(quantity=1), Note(quantity=2)])
    result = await Note.delete_all()
    assert isinstance(result, WriterResult)
    assert result.deleted_count == 2


async def test_the_delete_of_a_document_gives_a_writer_result(database):
    note = await Note(quantity=1).insert()
    result = await note.delete()
    assert isinstance(result, WriterResult)
    assert result.deleted_count == 1


async def test_replace_one_gives_a_writer_result(database):
    await Note.insert_many([Note(quantity=1)])
    result = await Note.find_one(Note.quantity == 1).replace_one(
        Note(quantity=4)
    )
    assert isinstance(result, WriterResult)
    assert result.modified_count == 1


async def test_a_queued_write_still_gives_none(database):
    notes = [Note(quantity=1), Note(quantity=2)]
    async with BulkWriter() as writer:
        assert await Note.insert_many(notes, bulk_writer=writer) is None
        assert (
            await Note.find(Note.quantity == 1).update(
                Set({Note.quantity: 3}), bulk_writer=writer
            )
            is None
        )
        assert (
            await Note.find(Note.quantity == 2).delete(bulk_writer=writer)
            is None
        )


def test_an_unacknowledged_write_has_no_counts_and_does_not_raise():
    raw = InsertManyResult([1, 2], acknowledged=False)
    result = WriterResult.from_insert_many(raw)
    assert result.acknowledged is False
    assert result.inserted_count is None
    assert result.raw is raw
    raw = UpdateResult({"ok": 1}, acknowledged=False)
    result = WriterResult.from_update(raw)
    assert result.acknowledged is False
    assert result.matched_count is None
    assert result.modified_count is None
    raw = DeleteResult({"ok": 1}, acknowledged=False)
    assert WriterResult.from_delete(raw).deleted_count is None


# the public names of each driver result that WriterResult reads through `raw`
# on purpose (any other driver attribute is read via raw)
THROUGH_RAW = {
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
    driver_class,
):
    """The thin layer stays aligned with the driver: a name that the driver
    result has, that WriterResult lacks and that is not on the short list of
    names read through `raw`, fails here (a new name of a new driver version
    too)."""
    public = {name for name in dir(driver_class) if not name.startswith("_")}
    known = {f.name for f in dataclasses.fields(WriterResult)} | {
        name
        for name, member in inspect.getmembers(WriterResult)
        if isinstance(member, property)
    }
    missing = public - known - THROUGH_RAW[driver_class.__name__]
    assert not missing, f"{driver_class.__name__}: {sorted(missing)}"
    # the list of the names read through raw holds only names that exist
    assert THROUGH_RAW[driver_class.__name__] <= public


async def test_a_write_without_acknowledgement_gives_acknowledged_false():
    async with init_with_client_options(Note, client_options={"w": "0"}):
        many = await Note.insert_many([Note(quantity=1), Note(quantity=2)])
        assert many.acknowledged is False
        assert many.inserted_count is None
        assert len(many.inserted_ids) == 2
        updated = await Note.find(Note.quantity == 1).update(
            Set({Note.quantity: 3})
        )
        assert updated.acknowledged is False
        assert updated.modified_count is None
        deleted = await Note.find(Note.quantity == 3).delete()
        assert deleted.acknowledged is False
        assert deleted.deleted_count is None

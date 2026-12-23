"""The `delete()` of a document of a class with soft delete gives a
`WriterResult` too (row D6): the row is marked, `deleted_count` is the number
of rows marked and `raw` a `DeleteResult` built from the update. A write that
the server does not acknowledge (`w=0`) gives `acknowledged=False` and no
error, also for the soft delete of a document, of a query and for
`restore()`."""

import pytest
from bson import ObjectId
from pymongo.results import DeleteResult

from beanie import Document
from beanie.bulk import BulkWriter, WriterResult
from tests.support.database import init, server_dsn

pytestmark = pytest.mark.contract


class SoftNote(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(SoftNote) as database:
        yield database


async def test_the_delete_of_a_soft_delete_document_gives_a_writer_result(
    database,
):
    doc = await SoftNote(n=1).insert()
    result = await doc.delete()
    assert isinstance(result, WriterResult)
    assert result.acknowledged is True
    assert result.deleted_count == 1
    assert isinstance(result.raw, DeleteResult)
    assert doc.is_deleted()


async def test_a_second_delete_writes_nothing_and_says_so(database):
    doc = await SoftNote(n=1).insert()
    await doc.delete()
    result = await doc.delete()
    assert isinstance(result, WriterResult)
    assert result.deleted_count == 0


async def test_soft_delete_of_a_hard_deleted_row_returns_zero_deleted_count(
    database,
):
    doc = await SoftNote(n=1).insert()
    await SoftNote.get_pymongo_collection().delete_one({"_id": doc.id})
    result = await doc.delete()
    assert isinstance(result, WriterResult)
    assert result.acknowledged is True
    assert result.deleted_count == 0
    assert isinstance(result.raw, DeleteResult)
    assert not doc.is_deleted()
    assert (
        await SoftNote.get_pymongo_collection().find_one({"_id": doc.id})
        is None
    )


async def test_soft_delete_of_a_row_already_marked_in_db_returns_zero_deleted_count(
    database,
):
    doc = await SoftNote(n=1).insert()
    other = await SoftNote.get(doc.id)
    assert other is not None
    await other.delete()
    stored_before = await SoftNote.get_pymongo_collection().find_one(
        {"_id": doc.id}
    )
    assert stored_before is not None
    first_mark = stored_before["_deleted_at"]
    assert first_mark is not None

    result = await doc.delete()
    assert isinstance(result, WriterResult)
    assert result.acknowledged is True
    assert result.deleted_count == 0
    assert isinstance(result.raw, DeleteResult)

    stored_after = await SoftNote.get_pymongo_collection().find_one(
        {"_id": doc.id}
    )
    assert stored_after is not None
    assert stored_after["_deleted_at"] == first_mark


async def test_soft_delete_of_an_explicit_id_missing_row_returns_zero(
    database,
):
    doc = SoftNote(id=ObjectId(), n=1)
    result = await doc.delete()
    assert isinstance(result, WriterResult)
    assert result.acknowledged is True
    assert result.deleted_count == 0
    assert isinstance(result.raw, DeleteResult)
    assert not doc.is_deleted()


async def test_a_queued_soft_delete_gives_none(database):
    doc = await SoftNote(n=1).insert()
    async with BulkWriter() as writer:
        assert await doc.delete(bulk_writer=writer) is None


async def test_a_soft_delete_without_acknowledgement_does_not_raise(
    monkeypatch,
):
    dsn = server_dsn()
    monkeypatch.setenv("MONGODB_DSN", f"{dsn}{'&' if '?' in dsn else '/?'}w=0")
    async with init(SoftNote):
        doc = await SoftNote(n=1).insert()
        result = await doc.delete()
        assert isinstance(result, WriterResult)
        assert result.acknowledged is False
        assert result.deleted_count is None
        assert doc.is_deleted()
        other = await SoftNote(n=2).insert()
        many = await SoftNote.find(SoftNote.n == 2).delete()
        assert many.acknowledged is False
        assert many.deleted_count is None
        await other.restore()

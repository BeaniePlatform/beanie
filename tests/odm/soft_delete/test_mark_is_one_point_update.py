"""The soft delete and the restore of a document write only the mark (rows
D5, D7, D8, D22), and the mark on the object follows the write. Neither saves
the whole document (a change of another writer is not written back with the
old value), and the object gets the mark after the write has been applied."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import ExternalError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Counter(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True


class CounterWithRevision(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True
        use_revision = True


@pytest.fixture
async def database():
    async with init(Counter, CounterWithRevision) as database:
        yield database


async def _row(model, document_id):
    return await model.get_pymongo_collection().find_one({"_id": document_id})


async def test_delete_does_not_write_back_a_change_of_another_writer(database):
    first = await Counter(n=1).insert()
    stale = await Counter.get(first.id)
    await Counter.find_one(Counter.id == first.id).update({"$set": {"n": 99}})
    await stale.delete()
    row = await _row(Counter, first.id)
    assert row["n"] == 99
    assert row["_deleted_at"] is not None


async def test_restore_does_not_write_back_a_change_of_another_writer(
    database,
):
    first = await Counter(n=1).insert()
    await first.delete()
    stale = await Counter.find_one(Counter.id == first.id, with_deleted=True)
    await Counter.find_one(Counter.id == first.id, with_deleted=True).update(
        {"$set": {"n": 99}}
    )
    await stale.restore()
    row = await _row(Counter, first.id)
    assert row["n"] == 99
    assert row["_deleted_at"] is None


async def test_a_failed_delete_leaves_the_object_not_deleted_and_can_be_repeated(
    database,
):
    first = await CounterWithRevision(n=1).insert()
    with pytest.raises(ExternalError):
        await first.delete(hint="no_such_index")
    assert first.is_deleted() is False
    await first.delete()
    assert first.is_deleted() is True
    assert (await _row(CounterWithRevision, first.id))[
        "_deleted_at"
    ] is not None


async def test_queued_delete_marks_the_object_when_the_write_is_applied(
    database,
):
    first = await Counter(n=1).insert()
    async with BulkWriter() as writer:
        await first.delete(bulk_writer=writer)
        assert first.is_deleted() is False
    assert first.is_deleted() is True
    assert (await _row(Counter, first.id))["_deleted_at"] is not None


async def test_queued_restore_unmarks_the_object_when_the_write_is_applied(
    database,
):
    first = await Counter(n=1).insert()
    await first.delete()
    async with BulkWriter() as writer:
        await first.restore(bulk_writer=writer)
        assert first.is_deleted() is True
    assert first.is_deleted() is False
    assert (await _row(Counter, first.id))["_deleted_at"] is None


async def test_delete_changes_the_revision_and_the_object_has_it(database):
    first = await CounterWithRevision(n=1).insert()
    before = first.beanie_state.revision_id
    await first.delete()
    stored = await CounterWithRevision.find_one(
        CounterWithRevision.id == first.id, with_deleted=True
    )
    assert first.beanie_state.revision_id != before
    assert stored.beanie_state.revision_id == first.beanie_state.revision_id

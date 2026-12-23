"""`insert_many` takes the saved state of every document it wrote, as
`insert` does, so `is_changed` and `save_changes` work right after it."""

from typing import Any

import pytest
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError, StateManagementOffError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Parcel(Document):
    weight: int

    class Settings:
        use_state_management = True


class PlainParcel(Document):
    weight: int


@pytest.fixture
async def database():
    async with init(Parcel, PlainParcel) as database:
        yield database


async def test_a_document_is_unchanged_right_after_insert_many(database):
    first, second = Parcel(weight=1), Parcel(weight=2)
    await Parcel.insert_many([first, second])
    assert first.beanie_state.is_changed is False
    assert second.beanie_state.is_changed is False
    assert first.beanie_state.saved_state is not None


async def test_save_changes_works_right_after_insert_many(database):
    doc = Parcel(weight=7)
    await Parcel.insert_many([doc])
    doc.weight = 8
    assert doc.beanie_state.is_changed is True
    await doc.save_changes()
    stored = await Parcel.get(doc.id)
    assert stored is not None
    assert stored.weight == 8


async def test_a_refused_batch_takes_no_state(database):
    doc = Parcel(weight=1)
    batch: list[Any] = [doc, PlainParcel(weight=2)]
    with pytest.raises(QueryError):
        await Parcel.insert_many(batch)
    assert doc.beanie_state.saved_state is None


async def test_a_model_without_state_management_is_not_affected(database):
    doc = PlainParcel(weight=1)
    await PlainParcel.insert_many([doc])
    assert await PlainParcel.count() == 1
    with pytest.raises(StateManagementOffError):
        _ = doc.beanie_state.saved_state


async def test_a_failed_write_takes_no_state(database):
    taken = await Parcel(weight=0).insert()
    clash = Parcel(weight=1)
    clash.id = taken.id
    other = Parcel(weight=2)
    with pytest.raises(BulkWriteError):
        await Parcel.insert_many([clash, other])
    assert clash.beanie_state.saved_state is None
    assert other.beanie_state.saved_state is None


async def test_the_state_of_a_bulk_writer_insert_many_is_taken_at_commit(
    database,
):
    doc = Parcel(weight=1)
    async with BulkWriter() as bulk:
        await Parcel.insert_many([doc], bulk_writer=bulk)
        assert doc.beanie_state.saved_state is None
    assert doc.beanie_state.saved_state is not None

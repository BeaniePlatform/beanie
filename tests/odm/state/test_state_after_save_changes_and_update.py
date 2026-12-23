"""After `save_changes()` and after an update of the document itself the
state is the stored one: nothing is changed, nothing is pending, the row has
the new values. A query that asks for the new document gives a tracked one."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.operators import Set
from beanie.queries import UpdateResponse
from tests.support.database import init

pytestmark = pytest.mark.feature


class ParcelDetail(BaseModel):
    weight: int = 1
    label: str = "a"


class Parcel(Document):
    width: int = 1
    height: int = 2
    detail: ParcelDetail = ParcelDetail()

    class Settings:
        use_state_management = True


class ReplacingParcel(Parcel):
    class Settings:
        use_state_management = True
        state_management_replace_objects = True


@pytest.fixture
async def database():
    async with init(Parcel, ReplacingParcel) as db:
        yield db


def parcel(model=Parcel):
    return model(width=1, height=2, detail=ParcelDetail(weight=1, label="a"))


async def test_save_changes_still_writes_the_change(database):
    doc = await parcel().insert()
    doc.width = 5
    doc.detail.weight = 7
    await doc.save_changes()
    stored = await Parcel.get(doc.id)
    assert stored is not None
    assert (stored.width, stored.detail.weight) == (5, 7)
    assert not doc.beanie_state.is_changed


async def test_save_changes_with_nothing_to_save_returns_none(database):
    doc = await parcel().insert()
    assert await doc.save_changes() is None
    assert not doc.beanie_state.is_changed


async def test_nothing_is_pending_when_nothing_changed(database):
    doc = await parcel().insert()
    assert doc.beanie_state.has_pending_write is False
    assert doc.beanie_state.changes() == {}


@pytest.mark.parametrize("model", [Parcel, ReplacingParcel])
async def test_a_pending_write_goes_with_a_non_empty_report_of_changes(
    database, model
):
    doc = await parcel(model).insert()
    doc.height = 9
    doc.detail.label = "b"
    state = doc.beanie_state
    assert state.is_changed
    assert state.has_pending_write
    assert state.changes()


async def test_a_query_that_returns_the_new_document_still_snapshots_it(
    database,
):
    # Only the update the document makes on itself drops the snapshot of the
    # returned copy. Asking for NEW_DOCUMENT yourself gives a tracked document.
    doc = await parcel().insert()
    fresh = await Parcel.find_one(Parcel.id == doc.id).update(
        Set({"width": 9}), response_type=UpdateResponse.NEW_DOCUMENT
    )
    assert fresh is not None
    assert fresh.width == 9
    assert fresh.beanie_state.saved_state is not None
    assert not fresh.beanie_state.is_changed


async def test_update_on_the_document_leaves_it_unchanged_and_stored(database):
    doc = await parcel().insert()
    await doc.update(Set({"width": 9}))
    assert doc.width == 9
    assert not doc.beanie_state.is_changed
    stored = await Parcel.get(doc.id)
    assert stored is not None
    assert stored.width == 9

"""A class with state management off takes no snapshot on a write: the
write paths run for every document, and the state of such a class stays
empty (the public methods of the state refuse, so the saved snapshot is read
from the state itself)."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class PlainParcel(Document):
    weight: int


@pytest.fixture
async def database():
    async with init(PlainParcel) as database:
        yield database


async def test_insert_leaves_no_snapshot(database):
    parcel = await PlainParcel(weight=1).insert()
    assert parcel.beanie_state._base.saved is None


async def test_save_leaves_no_snapshot(database):
    parcel = PlainParcel(weight=1)
    await parcel.save()
    parcel.weight = 2
    await parcel.save()
    assert parcel.beanie_state._base.saved is None

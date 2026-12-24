"""`update(..., upsert=True)` on a document with a UUID id: it looks for the
stored row by the id as the database holds it."""

from uuid import UUID, uuid4

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Insert, before_event
from tests.support.database import init

pytestmark = pytest.mark.feature


INSERTED: list[UUID] = []


class Parcel(Document):
    id: UUID = Field(default_factory=uuid4)
    weight: int = 0

    @before_event(Insert)
    def note_insert(self):
        INSERTED.append(self.id)


@pytest.fixture
async def database():
    async with init(Parcel) as database:
        yield database


async def test_an_upsert_inserts_an_absent_document_and_updates_it(database):
    parcel = Parcel(weight=1)

    await parcel.update({"$inc": {"weight": 1}}, upsert=True)

    assert (await Parcel.get(parcel.id)).weight == 2


async def test_an_upsert_updates_a_stored_document(database):
    parcel = await Parcel(weight=5).insert()
    INSERTED.clear()

    await Parcel(id=parcel.id).update({"$inc": {"weight": 1}}, upsert=True)

    assert (await Parcel.get(parcel.id)).weight == 6
    assert INSERTED == []

"""A document with an id of its own type: a `uuid.UUID` made by a factory and
an `int` that is given."""

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from bson import Decimal128
from pydantic import Field

from beanie import Document
from beanie._odm.utils.raw_decode import plan_for
from beanie.fields import DecimalAnnotation, PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Event(Document):
    id: UUID = Field(default_factory=uuid4)
    title: str


class Seat(Document):
    id: int
    label: str


class Cost(Document):
    id: DecimalAnnotation
    label: str


class Note(Document):
    label: str


class Tagged(Document):
    id: PydanticObjectId
    label: str


class Price(Document):
    id: Decimal
    label: str


@pytest.fixture
async def database():
    async with init(Event, Seat, Price) as database:
        yield database


async def test_a_uuid_id_is_read_back_as_a_uuid(database):
    event = Event(title="TEST")
    await event.insert()

    loaded = await Event.get(event.id)

    assert isinstance(loaded.id, UUID)
    assert loaded.id == event.id


async def test_an_integer_id_is_read_back_as_an_int(database):
    seat = Seat(label="TEST", id=1)
    await seat.insert()

    loaded = await Seat.get(seat.id)

    assert isinstance(loaded.id, int)
    assert loaded.id == 1


async def test_a_decimal128_id_row_is_read_back_by_every_read(database):
    await Price.get_pymongo_collection().insert_one(
        {"_id": Decimal128("1.5"), "label": "TEST"}
    )

    assert (await Price.find().to_list())[0].id == Decimal("1.5")
    assert (await Price.find_one(Price.label == "TEST")).id == Decimal("1.5")
    assert (await Price.get(Decimal("1.5"))).id == Decimal("1.5")


@pytest.mark.parametrize("model", [Cost, Note, Tagged])
def test_the_raw_decode_plan_reads_the_id_from_the_stored_key(model):
    plan = plan_for(model)

    assert plan is not None
    assert "_id" in plan[1]
    assert "id" not in plan[1]

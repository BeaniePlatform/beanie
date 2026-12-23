"""`beanie_state.snapshot()` takes the current values as the saved state,
without going to the database; the previous snapshot moves back only when
something changed."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import PydanticObjectId
from tests.support.database import init


class ParcelDetail(BaseModel):
    count: int = 100
    text: str = "test"
    marks: list[int] = [1, 2, 3, 4, 5]


class Parcel(Document):
    weight: int
    volume: int
    detail: ParcelDetail

    class Settings:
        use_state_management = True


class KeptParcel(Document):
    weight: int
    volume: int
    detail: ParcelDetail

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class Counter(Document):
    amount: int

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def database():
    async with init(Parcel, KeptParcel, Counter) as database:
        yield database


pytestmark = pytest.mark.unit


def test_repeated_snapshot_overwrites_the_saved_state(database):
    parcel = Parcel(
        weight=5, volume=9, detail=ParcelDetail(count=7, text="alpha")
    )
    assert parcel.beanie_state.saved_state is None
    assert parcel.beanie_state.previous_saved_state is None

    parcel.id = PydanticObjectId()
    parcel.beanie_state.snapshot()
    assert parcel.beanie_state.saved_state == {
        "weight": 5,
        "volume": 9,
        "detail": {"count": 7, "text": "alpha", "marks": [1, 2, 3, 4, 5]},
        "_id": parcel.id,
    }
    assert parcel.beanie_state.previous_saved_state is None

    parcel.weight = 12
    parcel.volume = 20
    parcel.beanie_state.snapshot()
    assert parcel.beanie_state.saved_state == {
        "weight": 12,
        "volume": 20,
        "detail": {"count": 7, "text": "alpha", "marks": [1, 2, 3, 4, 5]},
        "_id": parcel.id,
    }
    # a class without save_previous never fills the previous snapshot
    assert parcel.beanie_state.previous_saved_state is None


def test_save_previous_shifts_the_old_snapshot_back_only_when_something_changed(
    database,
):
    parcel = KeptParcel(
        weight=5, volume=9, detail=ParcelDetail(count=7, text="alpha")
    )
    assert parcel.beanie_state.saved_state is None
    assert parcel.beanie_state.previous_saved_state is None

    parcel.id = PydanticObjectId()
    detail = {"count": 7, "text": "alpha", "marks": [1, 2, 3, 4, 5]}
    first = {"weight": 5, "volume": 9, "detail": detail, "_id": parcel.id}
    second = {"weight": 12, "volume": 20, "detail": detail, "_id": parcel.id}

    parcel.beanie_state.snapshot()
    assert parcel.beanie_state.saved_state == first
    assert parcel.beanie_state.previous_saved_state is None

    parcel.weight = 12
    parcel.volume = 20
    parcel.beanie_state.snapshot()
    assert parcel.beanie_state.saved_state == second
    assert parcel.beanie_state.previous_saved_state == first

    # nothing changed since the last snapshot: both snapshots stay
    parcel.beanie_state.snapshot()
    assert parcel.beanie_state.saved_state == second
    assert parcel.beanie_state.previous_saved_state == first


async def test_snapshot_takes_the_current_values_as_saved_without_a_write(
    database,
):
    counter = await Counter(amount=1).insert()
    counter.amount = 3
    counter.beanie_state.snapshot()
    assert counter.beanie_state.saved_state["amount"] == 3
    assert counter.beanie_state.is_changed is False
    stored = await Counter.get(counter.id)
    assert stored.amount == 1


def test_snapshot_of_a_document_without_an_id_does_nothing(database):
    counter = Counter(amount=1)
    counter.beanie_state.snapshot()
    assert counter.beanie_state.saved_state is None

"""A tracked document and its state are freed together without the garbage
collector: a loaded document is freed the moment its last reference (and the
reference of its state) goes, not whenever the collector finds a cycle. A
copy, a deep copy and a pickle of a document each get a state of their own
with the same baseline."""

import copy
import gc
import pickle
import weakref

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class ParcelDetail(BaseModel):
    count: int = 100
    text: str = "test"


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


@pytest.fixture
async def database():
    async with init(Parcel, KeptParcel) as database:
        yield database


@pytest.fixture
def no_gc(database):
    gc.collect()
    gc.disable()
    yield
    gc.enable()


def _new(cls=Parcel):
    # snapshot() leaves a document without an id alone
    return cls(
        id=PydanticObjectId(), weight=1, volume=2, detail=ParcelDetail()
    )


def test_a_tracked_document_is_freed_without_the_collector(database, no_gc):
    document = _new()
    document.beanie_state.snapshot()
    ref = weakref.ref(document)
    del document
    assert ref() is None


async def test_a_saved_and_changed_document_is_freed_without_the_collector(
    database,
    no_gc,
):
    document = _new()
    await document.insert()
    document.weight = 5
    await document.save_changes()
    assert document.beanie_state.is_changed is False
    ref = weakref.ref(document)
    del document
    assert ref() is None


async def test_loaded_documents_are_freed_without_the_collector(
    database, no_gc
):
    await _new().insert()
    loaded = await Parcel.find_all().to_list()
    refs = [weakref.ref(d) for d in loaded]
    del loaded
    assert all(ref() is None for ref in refs)


def test_the_state_of_a_dropped_document_still_answers(database, no_gc):
    document = _new()
    document.beanie_state.snapshot()
    state = document.beanie_state
    del document
    state.rollback()
    assert state.is_changed is False


def test_a_copy_sees_the_saved_baseline_of_its_source(database):
    document = _new(KeptParcel)
    document.beanie_state.snapshot()
    document.weight = 7
    document.beanie_state.snapshot()
    duplicate = document.model_copy()
    assert (
        duplicate.beanie_state.saved_state == document.beanie_state.saved_state
    )
    assert (
        duplicate.beanie_state.previous_saved_state
        == document.beanie_state.previous_saved_state
    )
    assert duplicate.beanie_state is not document.beanie_state


def test_a_copy_does_not_write_through_to_its_source(database):
    document = _new()
    document.beanie_state.snapshot()
    duplicate = document.model_copy()
    duplicate.weight = 99
    duplicate.beanie_state.snapshot()
    assert document.beanie_state.saved_state["weight"] == 1
    assert duplicate.beanie_state.saved_state["weight"] == 99


def test_a_copy_outlives_its_source(database, no_gc):
    document = _new()
    document.beanie_state.snapshot()
    duplicate = document.model_copy()
    del document
    duplicate.weight = 3
    assert duplicate.beanie_state.changes() == {"weight": 3}


def test_a_deep_copy_keeps_its_baseline_and_is_independent(database):
    document = _new()
    document.beanie_state.snapshot()
    duplicate = copy.deepcopy(document)
    duplicate.weight = 11
    assert duplicate.beanie_state.changes() == {"weight": 11}
    assert document.beanie_state.is_changed is False


def test_a_pickled_tracked_document_keeps_its_baseline(database):
    document = _new()
    document.beanie_state.snapshot()
    again = pickle.loads(pickle.dumps(document))
    again.weight = 4
    assert again.beanie_state.changes() == {"weight": 4}

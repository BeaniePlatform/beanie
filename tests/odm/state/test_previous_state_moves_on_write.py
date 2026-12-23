"""`save()`, `replace()` and `refresh()` move the snapshots (what
`beanie_state.previous_changes()` shows) only when there was something to save
at the time of the write. With nothing to save the snapshots stay. A hook that
changes a field makes something to save."""

import pytest

from beanie import Document
from beanie.actions import Save, before_event
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Counter(Document):
    value: int = 0

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class QuietCounter(Document):
    value: int = 0

    class Settings:
        use_state_management = True
        state_management_save_previous = True

    @before_event(Save)
    def do_nothing(self):
        pass


class StampedCounter(Document):
    value: int = 0
    stamp: int = 0

    class Settings:
        use_state_management = True
        state_management_save_previous = True

    @before_event(Save)
    def put_stamp(self):
        self.stamp += 1


@pytest.fixture
async def database():
    async with init(Counter, QuietCounter, StampedCounter) as database:
        yield database


def snapshots(doc):
    return doc.beanie_state.saved_state, doc.beanie_state.previous_saved_state


async def test_two_saves_in_a_row_with_changes_move_the_snapshots(database):
    doc = await Counter(value=1).insert()
    doc.value = 2
    await doc.save()
    doc.value = 3
    await doc.save()
    assert doc.beanie_state.saved_state["value"] == 3
    assert doc.beanie_state.previous_saved_state["value"] == 2
    assert doc.beanie_state.previous_changes() == {"value": 3}


async def test_a_save_with_nothing_to_save_keeps_the_snapshots(database):
    doc = await Counter(value=1).insert()
    doc.value = 2
    await doc.save()
    before = snapshots(doc)
    await doc.save()
    await doc.save()
    assert snapshots(doc) == before
    assert doc.beanie_state.previous_changes() == {"value": 2}


async def test_a_quiet_hook_leaves_the_snapshots_when_nothing_changed(
    database,
):
    doc = await QuietCounter(value=1).insert()
    doc.value = 2
    await doc.save()
    before = snapshots(doc)
    await doc.save()
    assert snapshots(doc) == before


async def test_a_hook_that_changes_a_field_makes_something_to_save(database):
    doc = await StampedCounter(value=1).insert()
    first = doc.stamp
    await doc.save()  # nothing edited, the hook changes stamp
    assert doc.stamp == first + 1
    assert doc.beanie_state.previous_saved_state["stamp"] == first
    assert doc.beanie_state.saved_state["stamp"] == first + 1
    assert doc.beanie_state.previous_changes() == {"stamp": first + 1}


async def test_replace_with_nothing_to_save_keeps_the_snapshots(database):
    doc = await Counter(value=1).insert()
    doc.value = 2
    await doc.replace()
    before = snapshots(doc)
    await doc.replace()
    assert snapshots(doc) == before


async def test_replace_with_a_change_moves_the_snapshots(database):
    doc = await Counter(value=1).insert()
    doc.value = 2
    await doc.replace()
    doc.value = 3
    await doc.replace()
    assert doc.beanie_state.previous_saved_state["value"] == 2
    assert doc.beanie_state.saved_state["value"] == 3


async def test_sync_with_nothing_new_keeps_the_snapshots(database):
    doc = await Counter(value=1).insert()
    doc.value = 2
    await doc.save()
    before = snapshots(doc)
    await doc.refresh()
    assert snapshots(doc) == before


async def test_sync_that_brings_a_change_moves_the_snapshots(database):
    doc = await Counter(value=1).insert()
    other = await Counter.get(doc.id)
    other.value = 5
    await other.save()
    await doc.refresh()
    assert doc.value == 5
    assert doc.beanie_state.saved_state["value"] == 5
    assert doc.beanie_state.previous_saved_state["value"] == 1


def test_a_bare_snapshot_of_an_unchanged_document_keeps_the_previous(
    database,
):
    doc = Counter(value=1)
    doc.id = PydanticObjectId()
    doc.beanie_state.snapshot()
    doc.value = 2
    doc.beanie_state.snapshot()
    before = snapshots(doc)
    doc.beanie_state.snapshot()
    assert snapshots(doc) == before
    assert doc.beanie_state.previous_saved_state["value"] == 1

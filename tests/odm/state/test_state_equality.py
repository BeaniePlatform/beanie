"""A state compares by value: equal to `None` only while nothing is saved,
never equal to a foreign object, equal to a deep copy of itself."""

import copy

import pytest

from beanie import Document
from tests.support.database import init


class Note(Document):
    label: str

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Note) as database:
        yield database


pytestmark = pytest.mark.unit


async def test_a_state_equals_none_only_while_nothing_is_saved(database):
    empty = Note(label="new").beanie_state
    assert empty.__eq__(None) is True
    note = await Note(label="one").insert()
    assert note.beanie_state.__eq__(None) is False


async def test_a_state_is_not_equal_to_a_foreign_object(database):
    note = await Note(label="one").insert()
    assert note.beanie_state != 5
    assert note.beanie_state != {"label": "one"}


async def test_states_with_the_same_snapshots_are_equal(database):
    note = await Note(label="one").insert()
    copied = copy.deepcopy(note.beanie_state)
    assert copied == note.beanie_state
    note.label = "other"
    await note.save()
    assert copied != note.beanie_state


async def test_a_state_with_nothing_is_not_equal_to_a_saved_one(database):
    note = await Note(label="one").insert()
    assert Note(label="new").beanie_state != note.beanie_state
    assert note.beanie_state != Note(label="new").beanie_state

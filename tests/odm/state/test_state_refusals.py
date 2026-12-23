"""What a state answers when state management is off, when nothing was saved
yet, when `save_previous` is off and when it was copied or unpickled alone and
has no document: a named error with a message and a hint."""

import copy
import gc

import pytest

from beanie import Document
from beanie.exceptions import (
    DocumentGoneError,
    StateManagementOffError,
    StateNotSavedError,
)
from tests.support.database import init


class Note(Document):
    name: str = "note"
    price: float = 1.0

    class Settings:
        use_state_management = True


class NoteWithPrevious(Document):
    name: str = "note"
    price: float = 1.0

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class NoteOff(Document):
    name: str = "note"
    price: float = 1.0


class NoteWithIntId(Document):
    id: int
    name: str = "note"

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(
        Note, NoteWithPrevious, NoteOff, NoteWithIntId
    ) as database:
        yield database


pytestmark = pytest.mark.unit


ASKS_OF_A_STATE = {
    "is_changed": lambda state: state.is_changed,
    "changes": lambda state: state.changes(),
    "previous_changes": lambda state: state.previous_changes(),
    "rollback": lambda state: state.rollback(),
    "has_changed": lambda state: state.has_changed,
    "has_pending_write": lambda state: state.has_pending_write,
    "saved_state": lambda state: state.saved_state,
    "previous_saved_state": lambda state: state.previous_saved_state,
    "snapshot": lambda state: state.snapshot(),
    "changed_paths": lambda state: state.changed_paths(["name"]),
}


@pytest.mark.parametrize("ask", ASKS_OF_A_STATE.values(), ids=ASKS_OF_A_STATE)
@pytest.mark.parametrize("stored", [False, True], ids=["built", "stored"])
async def test_a_state_that_is_off_says_so(database, ask, stored):
    note = NoteOff()
    if stored:
        note = await note.insert()
    with pytest.raises(StateManagementOffError) as raised:
        ask(note.beanie_state)
    assert type(raised.value) is StateManagementOffError
    assert str(raised.value) == (
        "State management is turned off for this document"
    )
    assert raised.value.beanie_hint == (
        "Set use_state_management = True in the Settings of the class."
    )
    assert raised.value.collection == NoteOff.get_pymongo_collection().name
    assert raised.value.document_id == (note.id if stored else None)


@pytest.mark.parametrize("stored", [False, True], ids=["built", "stored"])
async def test_save_changes_of_a_document_with_state_off_says_so(
    database, stored
):
    note = NoteOff()
    if stored:
        note = await note.insert()
    with pytest.raises(StateManagementOffError) as raised:
        await note.save_changes()
    assert str(raised.value) == (
        "State management is turned off for this document"
    )


def test_is_changed_of_a_document_with_state_off_raises(database):
    note = NoteOff(name="a", price=9)
    with pytest.raises(StateManagementOffError):
        _ = note.beanie_state.is_changed


def test_has_changed_of_a_document_with_state_off_raises(database):
    note = NoteOff(name="a", price=9)
    with pytest.raises(StateManagementOffError):
        _ = note.beanie_state.has_changed


def test_is_changed_raises_before_any_state_has_been_saved(database):
    note = Note(name="a", price=9)
    with pytest.raises(StateNotSavedError):
        _ = note.beanie_state.is_changed


def test_has_changed_raises_before_any_state_has_been_saved(database):
    note = Note(name="a", price=9)
    with pytest.raises(StateNotSavedError):
        _ = note.beanie_state.has_changed


def test_has_changed_raises_before_any_state_has_been_saved_even_with_previous_tracking_on(
    database,
):
    # save_previous does not change the "state was never saved" check:
    # StateNotSavedError still comes first.
    note = NoteWithPrevious(name="a", price=9)
    with pytest.raises(StateNotSavedError):
        _ = note.beanie_state.has_changed


async def test_a_never_inserted_custom_id_document_cannot_save_changes(
    database,
):
    # the id is set up front (custom id type), but the document was never
    # inserted or loaded, so there is no saved state to compare against
    note = NoteWithIntId(id=0, name="a")
    with pytest.raises(StateNotSavedError):
        await note.save_changes()

    note.name = "b"
    with pytest.raises(StateNotSavedError):
        await note.save_changes()


def test_nothing_saved_gives_no_copy(database):
    note = Note(name="new")
    assert note.beanie_state.saved_state is None
    assert note.beanie_state.previous_saved_state is None


def test_a_document_that_was_never_saved_has_no_state(database):
    note = Note(name="new")
    with pytest.raises(StateNotSavedError, match="No state was saved"):
        note.beanie_state.changes()
    with pytest.raises(StateNotSavedError, match="No state was saved"):
        note.beanie_state.previous_changes()


async def test_has_changed_and_previous_changes_without_a_previous_snapshot(
    database,
):
    note = await NoteWithPrevious().insert()  # saved once: no previous yet
    assert note.beanie_state.has_changed is False
    assert note.beanie_state.previous_changes() == {}
    note.name = "edited"  # a pending edit is not a step: still no previous
    assert note.beanie_state.changes() == {"name": "edited"}
    assert note.beanie_state.previous_changes() == {}


async def test_a_state_still_answers_after_its_document_name_is_dropped(
    database,
):
    note = await NoteWithPrevious().insert()
    state = note.beanie_state
    del note
    gc.collect()
    assert state.is_changed is False


async def test_a_deep_copied_state_keeps_its_two_snapshots_but_no_document(
    database,
):
    note = await NoteWithPrevious(name="one").insert()
    note.name = "two"
    await note.save()
    state = note.beanie_state
    clone = copy.deepcopy(state)
    assert clone == state
    assert clone.previous_saved_state == state.previous_saved_state
    assert clone.previous_saved_state is not None
    with pytest.raises(DocumentGoneError):
        _ = clone.is_changed


async def test_the_previous_guard_names_a_state_that_is_off(database):
    note = await NoteOff().insert()
    with pytest.raises(StateManagementOffError) as raised:
        note.beanie_state.previous_changes()
    assert type(raised.value) is StateManagementOffError
    assert str(raised.value) == (
        "State management is turned off for this document"
    )
    assert raised.value.beanie_hint == (
        "Set use_state_management = True in the Settings of the class."
    )
    assert (raised.value.collection, raised.value.document_id) == (
        NoteOff.get_pymongo_collection().name,
        note.id,
    )


async def test_a_document_has_no_pending_write_until_something_changes(
    database,
):
    note = await Note().insert()
    assert note.beanie_state.has_pending_write is False
    note.name = "two"
    note.price = 7
    assert note.beanie_state.has_pending_write is True
    assert note.beanie_state.changes() == {"name": "two", "price": 7}


async def test_the_state_messages_are_exact(database):
    off = await NoteOff().insert()
    with pytest.raises(StateManagementOffError) as raised:
        off.beanie_state.changes()
    assert str(raised.value) == (
        "State management is turned off for this document"
    )
    document = Note(name="new")
    with pytest.raises(StateNotSavedError) as unsaved:
        document.beanie_state.changes()
    assert str(unsaved.value) == "No state was saved"

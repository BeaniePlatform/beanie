"""The state of a document is `beanie_state`: `is_changed`, `has_changed`,
`changes()`, `previous_changes()`, `rollback()`, `saved_state`,
`previous_saved_state`, `has_pending_write`. The names `document_state`,
`saved`, `previous`, `get_changes()` and `get_previous_changes()` never shipped,
so they are gone, not deprecated."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.unit


class Tracked(Document):
    name: str = ""

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def tracked():
    async with init(Tracked):
        document = Tracked(name="a")
        await document.insert()
        document.name = "b"
        await document.save_changes()
        document.name = "c"
        yield document


def test_the_group_gives_the_state_of_the_document(tracked):
    state = tracked.beanie_state
    assert state is tracked.beanie_state
    assert state.is_changed is True
    assert state.has_changed is True
    assert state.has_pending_write is True
    assert state.changes() == {"name": "c"}
    assert state.previous_changes() == {"name": "b"}
    assert state.saved_state is not None
    assert state.saved_state["name"] == "b"
    assert state.previous_saved_state is not None
    assert state.previous_saved_state["name"] == "a"


def test_the_names_that_never_shipped_are_gone_from_the_document():
    assert not hasattr(Tracked, "document_state")


def test_the_names_that_never_shipped_are_gone_from_the_state(tracked):
    state = tracked.beanie_state
    for name in ("saved", "previous", "get_changes", "get_previous_changes"):
        assert not hasattr(state, name), name


def test_the_flat_has_pending_write_is_gone(tracked):
    assert not hasattr(Tracked, "has_pending_write")

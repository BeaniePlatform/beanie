"""`beanie_state` is a name group. On the class it holds references to the
stored keys of the revision and of the deletion mark
(`Note.beanie_state.deleted_at`, the key the class stores it under);
`beanie_family` holds the reference of the class id key. On an instance the
same names are the values, next to the state (`changes()`, `is_changed`, ...)."""

import datetime as dt
import uuid

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.unit


class StateNote(Document):
    text: str = ""

    class Settings:
        use_state_management = True
        use_soft_delete = True
        use_revision = True


class NamedKeysNote(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True
        use_revision = True
        deleted_key = "gone"
        revision_key = "rev"
        class_key = "kind"


async def test_the_class_side_holds_references_to_the_default_keys():
    async with init(StateNote):
        assert str(StateNote.beanie_state.deleted_at) == "_deleted_at"
        assert str(StateNote.beanie_state.revision_id) == "_revision_id"
        assert str(StateNote.beanie_family.class_key) == "_class_id"


async def test_the_class_side_follows_v2_compatibility():
    async with init(StateNote, v2_compatibility=True):
        assert str(StateNote.beanie_state.deleted_at) == "deleted_at"
        assert str(StateNote.beanie_state.revision_id) == "revision_id"
        assert str(StateNote.beanie_family.class_key) == "_class_id"


async def test_the_class_side_follows_the_settings():
    async with init(NamedKeysNote, v2_compatibility=True):
        assert str(NamedKeysNote.beanie_state.deleted_at) == "gone"
        assert str(NamedKeysNote.beanie_state.revision_id) == "rev"
        assert str(NamedKeysNote.beanie_family.class_key) == "kind"


async def test_the_instance_side_holds_the_values():
    async with init(StateNote):
        note = StateNote(text="a")
        assert note.beanie_state.deleted_at is None
        await note.insert()
        assert isinstance(note.beanie_state.revision_id, uuid.UUID)
        assert note.beanie_state.deleted_at is None
        await note.delete()
        assert isinstance(note.beanie_state.deleted_at, dt.datetime)


async def test_the_state_of_the_instance_keeps_its_other_names():
    async with init(StateNote):
        note = StateNote(text="a")
        await note.insert()
        note.text = "b"
        assert note.beanie_state.is_changed is True
        assert note.beanie_state.changes() == {"text": "b"}
        assert note.beanie_model.settings.name == "StateNote"


async def test_the_class_side_has_only_the_two_references():
    async with init(StateNote):
        assert StateNote.beanie_state.deleted_at is not None
        with pytest.raises(AttributeError):
            StateNote.beanie_state.changes

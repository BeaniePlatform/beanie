"""The stored keys of the revision and of the soft delete: the default names
with an underscore, the 2.x names with `v2_compatibility`, the names of the
settings (which beat the flag), and what the keys change for the model
attributes, the revision conflict and the state of a document."""

import datetime as dt
import uuid

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import InitError, RevisionConflictError
from tests.support.database import init

pytestmark = pytest.mark.feature


class SoftNote(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True
        use_revision = True


class NamedKeysNote(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True
        use_revision = True
        deleted_key = "gone"
        revision_key = "rev"


class Dog(Document):
    name: str = ""


class TrackedNote(Document):
    text: str = ""

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        use_revision = True
        revision_key = "rev"


async def _row(model, document):
    collection = model.beanie_model.pymongo_collection()
    return await collection.find_one({"_id": document.id})


async def test_soft_delete_and_revision_work_through_the_api():
    async with init(SoftNote):
        note = SoftNote(text="a")
        await note.insert()
        assert isinstance(note.beanie_state.revision_id, uuid.UUID)
        first = note.beanie_state.revision_id

        note.text = "b"
        await note.save()
        assert (
            note.beanie_state.revision_id != first
        )  # a new revision on every write

        stale = await SoftNote.get(note.id)
        assert stale is not None
        note.text = "c"
        await note.save()
        stale.text = "x"
        with pytest.raises(RevisionConflictError):
            await stale.save()

        await note.delete()
        assert note.beanie_state.deleted_at is not None
        assert await SoftNote.find_all().to_list() == []  # live reads skip it
        assert len(await SoftNote.find_all(with_deleted=True).to_list()) == 1
        await note.restore()
        assert note.beanie_state.deleted_at is None
        assert len(await SoftNote.find_all().to_list()) == 1


async def test_a_named_key_setting_is_the_stored_name():
    async with init(NamedKeysNote):
        settings = NamedKeysNote.beanie_model.settings
        assert (settings.deleted_key, settings.revision_key) == ("gone", "rev")
        note = NamedKeysNote(text="a")
        await note.insert()
        await note.delete()
        row = await _row(NamedKeysNote, note)
        assert row is not None
        assert "gone" in row
        assert "rev" in row
        assert "deleted_at" not in row
        assert "revision_id" not in row


async def test_the_two_are_hidden_fields_not_public_names():
    async with init(SoftNote):
        # the public names are free; the model holds the state in two fields
        # with Beanie's own names
        fields = set(SoftNote.model_fields)
        assert {"beanie_revision_id", "beanie_deleted_at"} <= fields
        assert fields.isdisjoint({"revision_id", "deleted_at"})
        assert Dog.model_fields.keys().isdisjoint({"beanie_deleted_at"})
        note = SoftNote(text="a")
        assert not hasattr(note, "revision_id")
        assert not hasattr(note, "deleted_at")
        assert "beanie_deleted_at" not in note.model_dump()
        assert "beanie_revision_id" not in note.model_dump()


async def test_a_field_whose_stored_name_is_a_service_key_is_refused():
    class Clash(Document):
        mark: dt.datetime | None = Field(default=None, alias="_deleted_at")

        class Settings:
            use_soft_delete = True

    with pytest.raises(InitError) as caught:
        async with init(Clash):
            pass
    assert "_deleted_at" in str(caught.value)
    assert caught.value.beanie_hint


async def test_default_keys_are_stored_with_an_underscore():
    async with init(SoftNote):
        note = SoftNote(text="a")
        await note.insert()
        await note.delete()
        row = await _row(SoftNote, note)
        assert row is not None
        assert "_deleted_at" in row
        assert "_revision_id" in row
        assert "deleted_at" not in row
        assert "revision_id" not in row
        assert isinstance(note.beanie_state.deleted_at, dt.datetime)
        assert isinstance(note.beanie_state.revision_id, uuid.UUID)


async def test_v2_compatibility_stores_the_names_of_2x():
    async with init(SoftNote, v2_compatibility=True):
        note = SoftNote(text="a")
        await note.insert()
        await note.delete()
        row = await _row(SoftNote, note)
        assert row is not None
        assert "deleted_at" in row
        assert "revision_id" in row
        assert "_deleted_at" not in row
        assert "_revision_id" not in row
        assert isinstance(note.beanie_state.deleted_at, dt.datetime)


async def test_a_setting_beats_v2_compatibility():
    async with init(NamedKeysNote, v2_compatibility=True):
        note = NamedKeysNote(text="a")
        await note.insert()
        await note.delete()
        row = await _row(NamedKeysNote, note)
        assert row is not None
        assert "gone" in row
        assert "rev" in row
        assert "deleted_at" not in row
        assert "revision_id" not in row
        assert isinstance(note.beanie_state.deleted_at, dt.datetime)


async def test_the_class_side_of_beanie_state_is_a_reference_to_the_key():
    async with init(NamedKeysNote, Dog):
        assert str(NamedKeysNote.beanie_state.deleted_at) == "gone"
        assert str(NamedKeysNote.beanie_state.revision_id) == "rev"
        assert str(Dog.beanie_family.class_key) == "_class_id"
        # and it queries
        found = await NamedKeysNote.find(
            NamedKeysNote.beanie_state.deleted_at == None
        ).to_list()
        assert found == []


async def test_a_private_name_on_the_class_is_not_a_field():
    async with init(Dog):
        # no attribute of the class: pydantic's plain AttributeError
        for name in ("_class_id", "_revision_id", "_deleted_at"):
            with pytest.raises(AttributeError):
                getattr(Dog, name)


async def test_the_names_deleted_at_and_revision_id_are_free_for_users():
    class FreeNote(Document):
        deleted_at: str = "mine"
        revision_id: int = 7

        class Settings:
            use_soft_delete = True
            use_revision = True

    async with init(FreeNote):
        free = FreeNote()
        await free.insert()
        row = await _row(FreeNote, free)
        assert row is not None
        assert row["deleted_at"] == "mine"
        assert row["revision_id"] == 7
        assert "_revision_id" in row


# The keys of the stored row do not change what the model shows


# P25: the same as test_v2_compatibility_stores_the_names_of_2x
async def test_the_model_attributes_keep_their_names():
    async with init(NamedKeysNote):
        doc = await NamedKeysNote(text="a").insert()
        found = await NamedKeysNote.get(doc.id)
        assert found is not None
        assert found.beanie_state.revision_id == doc.beanie_state.revision_id
        assert found.beanie_state.revision_id is not None
        assert found.beanie_state.deleted_at is None


async def test_a_revision_conflict_is_found_under_the_key():
    async with init(NamedKeysNote):
        first = await NamedKeysNote(text="a").insert()
        stale = await NamedKeysNote.get(first.id)
        assert stale is not None
        first.text = "b"
        await first.save()
        stale.text = "c"
        with pytest.raises(RevisionConflictError):
            await stale.replace()
        assert (await NamedKeysNote.get(first.id)).text == "b"


async def test_the_revision_is_not_a_change_of_the_document():
    async with init(TrackedNote):
        doc = await TrackedNote(text="a").insert()
        doc.text = "b"
        await doc.save_changes()
        assert doc.beanie_state.previous_changes() == {"text": "b"}
        assert not doc.beanie_state.is_changed


async def test_soft_delete_hides_and_restores_under_the_2x_name():
    async with init(SoftNote, v2_compatibility=True):
        doc = await SoftNote(text="a").insert()
        await SoftNote.find_one(SoftNote.text == "a").delete()
        assert await SoftNote.find_one(SoftNote.text == "a") is None
        assert (await _row(SoftNote, doc))["deleted_at"] is not None
        await SoftNote.find_one(
            SoftNote.text == "a", with_deleted=True
        ).restore()
        assert await SoftNote.find_one(SoftNote.text == "a") is not None
        assert (await _row(SoftNote, doc))["deleted_at"] is None

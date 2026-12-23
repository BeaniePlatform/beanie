"""docs/odm/soft-delete.md: each example of the page, with the result that
the page promises."""

import pytest

from beanie import Document
from beanie.actions import Delete, Save, Update, after_event, before_event
from beanie.exceptions import QueryError, SoftDeleteNotEnabledError
from beanie.fields import Link, RestoreRules
from beanie.operators import NE

SEEN: list[str] = []


class SdNote(Document):
    text: str
    tag: str = ""

    class Settings:
        name = "doc_sd_note"
        use_soft_delete = True

    @before_event(Delete)
    def _before_delete(self):
        SEEN.append("before_delete")

    @after_event(Delete)
    def _after_delete(self):
        SEEN.append("after_delete")

    @before_event(Save)
    def _before_save(self):
        SEEN.append("save")

    @before_event(Update)
    def _before_update(self):
        SEEN.append("update")


class SdPlain(Document):
    text: str = ""

    class Settings:
        name = "doc_sd_plain"


class SdOwner(Document):
    text: str = ""
    note: Link[SdNote] | None = None

    class Settings:
        name = "doc_sd_owner"
        use_soft_delete = True


@pytest.fixture
async def notes(fresh):
    SEEN.clear()
    return await fresh(SdNote, SdPlain, SdOwner)


async def test_delete_marks_and_keeps_the_row(notes):
    note = await SdNote(text="a").insert()
    SEEN.clear()
    assert (await note.delete()).deleted_count == 1
    assert note.is_deleted() is True
    assert note.beanie_state.deleted_at is not None
    assert await notes["doc_sd_note"].count_documents({}) == 1
    # a soft delete runs the Delete actions, not Save or Update
    assert SEEN == ["before_delete", "after_delete"]


async def test_reading_skips_deleted_documents(notes):
    gone = await SdNote(text="a").insert()
    await gone.delete()
    await SdNote(text="b").insert()
    assert [n.text for n in await SdNote.find().to_list()] == ["b"]
    assert [n.text for n in await SdNote.find_all().to_list()] == ["b"]
    assert await SdNote.count() == 1
    assert await SdNote.distinct("text") == ["b"]
    assert await SdNote.find_one(SdNote.text == "a") is None
    assert await SdNote.get(gone.id) is None


async def test_with_deleted_reads_everything(notes):
    gone = await SdNote(text="a").insert()
    await gone.delete()
    await SdNote(text="b").insert()
    everything = await SdNote.find_many(with_deleted=True).to_list()
    assert sorted(n.text for n in everything) == ["a", "b"]
    one = await SdNote.find_one(SdNote.text == "a", with_deleted=True)
    assert one is not None
    assert one.id == gone.id
    assert (await SdNote.get(gone.id, with_deleted=True)).id == gone.id
    assert await SdNote.count(with_deleted=True) == 2
    only_deleted = await SdNote.find_many(
        NE(SdNote.beanie_state.deleted_at, None), with_deleted=True
    ).to_list()
    assert [n.text for n in only_deleted] == ["a"]


async def test_a_second_delete_keeps_the_first_time(notes):
    note = await SdNote(text="a").insert()
    await note.delete()
    first = note.beanie_state.deleted_at
    SEEN.clear()
    await note.delete()
    assert note.beanie_state.deleted_at == first
    assert SEEN == []


async def test_hard_delete_removes_the_row(notes):
    note = await SdNote(text="a").insert()
    await note.delete()
    result = await note.delete(hard=True)
    assert result.deleted_count == 1
    assert await notes["doc_sd_note"].count_documents({}) == 0


async def test_hard_true_on_a_plain_model_changes_nothing(notes):
    plain = await SdPlain(text="a").insert()
    await plain.delete(hard=True)
    assert await notes["doc_sd_plain"].count_documents({}) == 0


async def test_delete_with_a_query_is_soft_too(notes):
    for _ in range(2):
        await SdNote(text="c").insert()
    await SdNote.find(SdNote.text == "c").delete()
    assert await notes["doc_sd_note"].count_documents({}) == 2
    assert await SdNote.count() == 0
    assert await SdNote.count(with_deleted=True) == 2


async def test_find_and_delete_are_two_separate_things(notes):
    live = await SdNote(text="c").insert()
    dead = await SdNote(text="c").insert()
    await dead.delete()
    again = await SdNote.get(dead.id, with_deleted=True)
    first_time = again.beanie_state.deleted_at
    # with_deleted only decides what is found: a deleted note stays as it is
    await SdNote.find(SdNote.text == "c", with_deleted=True).delete()
    again = await SdNote.get(dead.id, with_deleted=True)
    assert again.beanie_state.deleted_at == first_time
    assert (await SdNote.get(live.id, with_deleted=True)).is_deleted()
    # hard=True removes what was found, live and deleted ones
    await SdNote.find(SdNote.text == "c", with_deleted=True).delete(hard=True)
    assert await notes["doc_sd_note"].count_documents({}) == 0


async def test_delete_all_hard_with_deleted_empties_the_collection(notes):
    for text in "ab":
        await SdNote(text=text).insert()
    await SdNote.find(SdNote.text == "a").delete()
    await SdNote.delete_all(hard=True)
    # a live note is removed for real; the deleted one stays
    assert await notes["doc_sd_note"].count_documents({}) == 1
    await SdNote.delete_all(hard=True, with_deleted=True)
    assert await notes["doc_sd_note"].count_documents({}) == 0


async def test_restore_one_and_many(notes):
    note = await SdNote(text="a", tag="old").insert()
    await note.delete()
    await note.restore()
    assert note.is_deleted() is False
    assert [n.id for n in await SdNote.find().to_list()] == [note.id]
    for _ in range(2):
        extra = await SdNote(text="x", tag="old").insert()
        await extra.delete()
    result = await SdNote.find(
        SdNote.tag == "old", with_deleted=True
    ).restore()
    assert result.modified_count == 2


async def test_restore_on_a_query_without_with_deleted_is_refused(notes):
    with pytest.raises(QueryError):
        await SdNote.find(SdNote.tag == "old").restore()


async def test_restore_without_the_setting_is_refused(notes):
    plain = await SdPlain(text="a").insert()
    with pytest.raises(SoftDeleteNotEnabledError):
        await plain.restore()
    assert plain.is_deleted() is False


async def test_restore_links_restores_the_loaded_linked_documents(notes):
    linked = await SdNote(text="target").insert()
    owner = await SdOwner(text="o", note=linked).insert()
    await linked.delete()
    await owner.delete()
    loaded = await SdOwner.get(owner.id, fetch_links=True, with_deleted=True)
    await loaded.restore()  # DO_NOTHING is the default
    assert (await SdNote.get(linked.id, with_deleted=True)).is_deleted()
    loaded = await SdOwner.get(owner.id, fetch_links=True, with_deleted=True)
    await loaded.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert not (await SdNote.get(linked.id, with_deleted=True)).is_deleted()

"""One rule for soft deleted rows (rows D17, D22, D26, D27): a search finds a
marked row only with `with_deleted=True`; a write (save, save_changes,
update, set, inc, current_date, replace, replace_many, refresh) works on what
the search found and has no search logic of its own. Without `with_deleted` a
write on a marked document finds nothing; with it, it works."""

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotFoundError, ReplaceError
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class SoftNote(Document):
    name: str = ""
    n: int = 0

    class Settings:
        use_soft_delete = True
        use_state_management = True


class Pebble(Document):
    name: str = ""
    n: int = 0


@pytest.fixture
async def database():
    async with init(SoftNote, Pebble) as database:
        yield database


async def marked(name="x"):
    note = await SoftNote(name=name).insert()
    await note.delete()
    return note


async def stored(note, key):
    row = await SoftNote.get_pymongo_collection().find_one({"_id": note.id})
    return row[key]


def not_found_text(note) -> str:
    return (
        f"the SoftNote {note.id} is not found: a row that is marked as "
        "deleted is found only with with_deleted=True"
    )


def not_found_hint(note) -> str:
    return (
        "Call restore() on the SoftNote to bring it back, or pass "
        "with_deleted=True to write the marked row."
    )


def assert_marked_row_refused(caught, note) -> None:
    assert str(caught.value) == not_found_text(note)
    assert caught.value.beanie_hint == not_found_hint(note)


# the default: a marked document is not found


async def test_save_of_a_marked_document_finds_nothing(database):
    note = await marked()
    note.name = "changed"
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.save()
    assert_marked_row_refused(caught, note)
    assert await stored(note, "name") == "x"
    assert await SoftNote.get_pymongo_collection().count_documents({}) == 1


async def test_update_of_a_marked_document_finds_nothing(database):
    note = await marked()
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.update(Set({"name": "changed"}))
    assert_marked_row_refused(caught, note)
    assert await stored(note, "name") == "x"


async def test_set_inc_and_current_date_of_a_marked_document_find_nothing(
    database,
):
    note = await marked()
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.set({"name": "changed"})
    assert_marked_row_refused(caught, note)
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.inc({"n": 1})
    assert_marked_row_refused(caught, note)
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.current_date({"stamp": True})
    assert_marked_row_refused(caught, note)
    assert await stored(note, "name") == "x"
    assert await stored(note, "n") == 0


async def test_replace_of_a_marked_document_finds_nothing(database):
    note = await marked()
    note.name = "changed"
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.replace()
    assert_marked_row_refused(caught, note)
    assert await stored(note, "name") == "x"


async def test_save_changes_of_a_marked_document_finds_nothing(database):
    note = await marked()
    note.name = "changed"
    with pytest.raises(DocumentNotFoundError):
        await note.save_changes()
    assert await stored(note, "name") == "x"


async def test_refresh_of_a_marked_document_finds_nothing(database):
    note = await marked()
    with pytest.raises(DocumentNotFoundError):
        await note.refresh()


async def test_replace_many_of_a_marked_document_finds_nothing(database):
    note = await marked()
    note.name = "changed"
    with pytest.raises(ReplaceError) as caught:
        await SoftNote.replace_many([note])
    assert str(caught.value) == (
        f"The SoftNote {note.id} is not in the database (a row that is "
        "marked as deleted is found only with with_deleted=True)"
    )
    assert caught.value.beanie_hint == (
        "Check that the id is stored in this collection (pass "
        "with_deleted=True for a soft-deleted row), or use insert_many for "
        "new documents."
    )
    assert await stored(note, "name") == "x"


# with_deleted=True: the write works


async def test_save_with_deleted_works_and_keeps_the_mark(database):
    note = await marked()
    note.name = "changed"
    await note.save(with_deleted=True)
    assert await stored(note, "name") == "changed"
    assert await stored(note, "_deleted_at") is not None
    assert await SoftNote.get_pymongo_collection().count_documents({}) == 1


async def test_update_set_inc_current_date_with_deleted_work(database):
    note = await marked()
    await note.update(Set({"name": "a"}), with_deleted=True)
    await note.set({"name": "b"}, with_deleted=True)
    await note.inc({"n": 2}, with_deleted=True)
    await note.current_date({"stamp": True}, with_deleted=True)
    assert await stored(note, "name") == "b"
    assert await stored(note, "n") == 2
    assert await stored(note, "stamp") is not None


async def test_replace_with_deleted_works(database):
    note = await marked()
    note.name = "changed"
    await note.replace(with_deleted=True)
    assert await stored(note, "name") == "changed"


async def test_save_changes_with_deleted_works(database):
    note = await marked()
    note.name = "changed"
    await note.save_changes(with_deleted=True)
    assert await stored(note, "name") == "changed"


async def test_refresh_with_deleted_works(database):
    note = await marked()
    await SoftNote.get_pymongo_collection().update_one(
        {"_id": note.id}, {"$set": {"name": "other"}}
    )
    await note.refresh(with_deleted=True)
    assert note.name == "other"


async def test_replace_many_with_deleted_works(database):
    live = await SoftNote(name="live").insert()
    gone = await marked("gone")
    live.name = "live2"
    gone.name = "gone2"
    await SoftNote.replace_many([live, gone], with_deleted=True)
    assert await stored(live, "name") == "live2"
    assert await stored(gone, "name") == "gone2"


# a live document and a plain class are not affected


async def test_a_live_document_works_without_the_parameter(database):
    note = await SoftNote(name="live").insert()
    note.name = "a"
    await note.save()
    await note.update(Set({"name": "b"}))
    note.name = "c"
    await note.replace()
    assert await stored(note, "name") == "c"
    await SoftNote.replace_many([note])


async def test_with_deleted_on_a_plain_class_changes_nothing(database):
    plain = await Pebble(name="p").insert()
    plain.name = "q"
    await plain.save(with_deleted=True)
    await plain.update(Set({"n": 1}), with_deleted=True)
    await plain.replace(with_deleted=True)
    await Pebble.replace_many([plain], with_deleted=True)
    await plain.refresh(with_deleted=True)
    assert plain.name == "q"


async def test_restore_still_works_on_a_marked_document(database):
    note = await marked()
    await note.restore()
    assert await stored(note, "_deleted_at") is None
    note.name = "back"
    await note.save()
    assert await stored(note, "name") == "back"

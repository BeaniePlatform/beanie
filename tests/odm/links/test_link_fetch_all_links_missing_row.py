"""`fetch_all_links()` reads the row of the document first and raises
`DocumentNotFoundError` when it is not found (deleted for good, or marked as
deleted), every time: also when every link of the document is loaded already,
and also for a class that has no link fields. `with_deleted=True` reads the
marked row."""

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature

MARKED_HINT = (
    "Pass with_deleted=True if the row is soft deleted, otherwise insert the "
    "document first."
)


class Tag(Document):
    label: str


class SoftTag(Document):
    label: str

    class Settings:
        use_soft_delete = True


class Note(Document):
    text: str
    tag: Link[Tag]


class SoftNote(Document):
    text: str
    tag: Link[SoftTag]

    class Settings:
        use_soft_delete = True


class Scrap(Document):
    text: str


@pytest.fixture
async def database():
    async with init(Tag, SoftTag, Note, SoftNote, Scrap) as database:
        yield database


async def loaded_note() -> Note:
    tag = await Tag(label="a").insert()
    note = await Note(text="n", tag=tag).insert()
    loaded = await Note.get(note.id, fetch_links=True)
    assert isinstance(loaded.tag, Tag)
    return loaded


async def loaded_soft_note() -> SoftNote:
    tag = await SoftTag(label="a").insert()
    note = await SoftNote(text="n", tag=tag).insert()
    loaded = await SoftNote.get(note.id, fetch_links=True)
    assert isinstance(loaded.tag, SoftTag)
    return loaded


async def test_a_row_deleted_for_good_is_refused_when_every_link_is_loaded(
    database,
):
    note = await loaded_note()
    await Note.find({"_id": note.id}).delete()
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.fetch_all_links()
    assert str(caught.value).startswith(
        f"fetch_all_links(): the row of this Note ({note.id}) is not found."
    )
    assert caught.value.beanie_hint == MARKED_HINT


async def test_a_marked_row_is_refused_when_every_link_is_loaded(database):
    note = await loaded_soft_note()
    await note.delete()
    with pytest.raises(DocumentNotFoundError) as caught:
        await note.fetch_all_links()
    assert "pass with_deleted=True" in str(caught.value)
    assert caught.value.beanie_hint == MARKED_HINT


async def test_a_marked_row_is_read_with_deleted_when_every_link_is_loaded(
    database,
):
    note = await loaded_soft_note()
    await note.delete()
    await note.fetch_all_links(with_deleted=True)
    assert isinstance(note.tag, SoftTag)


async def test_a_row_that_is_there_is_not_refused_when_every_link_is_loaded(
    database,
):
    note = await loaded_note()
    await note.fetch_all_links()
    assert isinstance(note.tag, Tag)


async def test_a_row_that_is_gone_is_refused_when_a_link_is_not_loaded(
    database,
):
    tag = await Tag(label="a").insert()
    note = await Note(text="n", tag=tag).insert()
    plain = await Note.get(note.id)
    assert isinstance(plain.tag, Link)
    await Note.find({"_id": note.id}).delete()
    with pytest.raises(DocumentNotFoundError):
        await plain.fetch_all_links()


async def test_a_class_without_links_is_refused_for_a_row_that_is_gone(
    database,
):
    scrap = await Scrap(text="s").insert()
    await Scrap.find({"_id": scrap.id}).delete()
    with pytest.raises(DocumentNotFoundError):
        await scrap.fetch_all_links()


async def test_a_document_that_is_not_saved_is_not_refused(database):
    tag = await Tag(label="a").insert()
    await Note(text="n", tag=tag).fetch_all_links()
    await Scrap(text="s").fetch_all_links()

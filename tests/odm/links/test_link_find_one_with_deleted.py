"""find_one with `with_deleted=True` and `fetch_links=True`.

A marked (soft deleted) document is found by every one-document call that
gets `with_deleted=True`, also when the links are fetched: `find_one`,
`get`, `first_or_none` of a query, and `find_one` with a projection. Without
the flag the marked document stays hidden. The many-query is the oracle.
"""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tag(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True


class Note(Document):
    text: str = ""
    tag: Link[Tag] | None = None

    class Settings:
        use_soft_delete = True


class NoteText(BaseModel):
    text: str


@pytest.fixture
async def notes():
    async with init(Tag, Note):
        tag = await Tag(label="t").insert()
        marked = await Note(text="marked", tag=tag).insert()
        alive = await Note(text="alive", tag=tag).insert()
        await marked.delete()
        yield marked, alive, tag


@pytest.fixture(params=[True, False], ids=["links", "plain"])
def links(request):
    return request.param


async def test_find_one_with_the_flag_finds_the_marked_document(notes, links):
    marked, _, _ = notes
    found = await Note.find_one(
        Note.id == marked.id, with_deleted=True, fetch_links=links
    )
    assert found is not None
    assert found.id == marked.id
    assert found.beanie_state.deleted_at is not None


async def test_find_one_without_the_flag_hides_the_marked_document(
    notes, links
):
    marked, _, _ = notes
    found = await Note.find_one(Note.id == marked.id, fetch_links=links)
    assert found is None


async def test_find_one_with_the_flag_and_links_gives_the_linked_document(
    notes,
):
    marked, _, tag = notes
    found = await Note.find_one(
        Note.id == marked.id, with_deleted=True, fetch_links=True
    )
    assert isinstance(found.tag, Tag)
    assert found.tag.id == tag.id


async def test_it_gives_what_the_many_query_gives(notes, links):
    marked, _, _ = notes
    many = await Note.find(
        Note.id == marked.id, with_deleted=True, fetch_links=links
    ).to_list()
    one = await Note.find_one(
        Note.id == marked.id, with_deleted=True, fetch_links=links
    )
    assert [one.id] == [item.id for item in many]


async def test_get_with_the_flag_finds_the_marked_document(notes, links):
    marked, _, _ = notes
    found = await Note.get(marked.id, with_deleted=True, fetch_links=links)
    assert found is not None
    assert found.id == marked.id


async def test_get_without_the_flag_hides_the_marked_document(notes, links):
    marked, _, _ = notes
    assert await Note.get(marked.id, fetch_links=links) is None


async def test_first_or_none_with_the_flag_finds_the_marked_document(
    notes, links
):
    marked, _, _ = notes
    found = await Note.find(
        Note.id == marked.id, with_deleted=True, fetch_links=links
    ).first_or_none()
    assert found is not None
    assert found.id == marked.id


async def test_first_or_none_without_the_flag_hides_it(notes, links):
    marked, _, _ = notes
    found = await Note.find(
        Note.id == marked.id, fetch_links=links
    ).first_or_none()
    assert found is None


async def test_find_one_with_a_projection_and_the_flag_finds_it(notes, links):
    marked, _, _ = notes
    found = await Note.find_one(
        Note.id == marked.id,
        with_deleted=True,
        fetch_links=links,
        projection_model=NoteText,
    )
    assert isinstance(found, NoteText)
    assert found.text == "marked"


async def test_find_one_with_a_projection_without_the_flag_hides_it(
    notes, links
):
    marked, _, _ = notes
    found = await Note.find_one(
        Note.id == marked.id, fetch_links=links, projection_model=NoteText
    )
    assert found is None


async def test_the_flag_does_not_bring_back_an_alive_document_twice(notes):
    _, alive, _ = notes
    found = await Note.find_one(
        Note.id == alive.id, with_deleted=True, fetch_links=True
    )
    assert found is not None
    assert found.id == alive.id


async def test_a_linked_document_that_is_marked_is_loaded_with_the_flag(
    notes,
):
    marked, _, tag = notes
    await tag.delete()
    found = await Note.find_one(
        Note.id == marked.id, with_deleted=True, fetch_links=True
    )
    many = (
        await Note.find(
            Note.id == marked.id, with_deleted=True, fetch_links=True
        ).to_list()
    )[0]
    assert type(found.tag) is type(many.tag)
    assert isinstance(found.tag, Tag)

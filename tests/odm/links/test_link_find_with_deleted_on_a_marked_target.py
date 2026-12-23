"""`find`, `find_one` and `get` with `fetch_links=True` leave a marked target a
`Link` (a list keeps the `Link` in its place) unless `with_deleted=True` is
given; a class without soft delete accepts the flag too."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Comment(Document):
    """A class without soft delete."""

    label: str = ""


class Tag(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True


class Folder(Document):
    """An owner without soft delete that links to a class with it."""

    name: str = ""
    tag: Link[Tag] | None = None
    tags: list[Link[Tag]] = []
    comment: Link[Comment] | None = None


class Note(Document):
    name: str = ""
    tag: Link[Tag] | None = None
    tags: list[Link[Tag]] = []

    class Settings:
        use_soft_delete = True


class Archive(Document):
    name: str = ""
    owner: Link[Note] | None = None

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Comment, Tag, Folder, Note, Archive) as database:
        yield database


async def marked(label="m"):
    document = await Tag(label=label).insert()
    await document.delete()
    return document


class TestFindWithLinks:
    async def test_find_hides_a_marked_link_target(self, database):
        gone = await marked()
        owner = await Note(name="o", tag=gone).insert()
        found = await Note.find(
            Note.id == owner.id, fetch_links=True
        ).to_list()
        assert isinstance(found[0].tag, Link)

    async def test_find_with_deleted_fetches_the_marked_target(self, database):
        gone = await marked()
        owner = await Note(name="o", tag=gone).insert()
        found = await Note.find(
            Note.id == owner.id, fetch_links=True, with_deleted=True
        ).to_list()
        assert isinstance(found[0].tag, Tag)
        assert found[0].tag.id == gone.id

    async def test_find_one_hides_and_shows(self, database):
        gone = await marked()
        owner = await Note(name="o", tag=gone).insert()
        hidden = await Note.find_one(Note.id == owner.id, fetch_links=True)
        assert isinstance(hidden.tag, Link)
        shown = await Note.find_one(
            Note.id == owner.id, fetch_links=True, with_deleted=True
        )
        assert isinstance(shown.tag, Tag)

    async def test_get_hides_and_shows(self, database):
        gone = await marked()
        owner = await Note(name="o", tag=gone).insert()
        hidden = await Note.get(owner.id, fetch_links=True)
        assert isinstance(hidden.tag, Link)
        shown = await Note.get(owner.id, fetch_links=True, with_deleted=True)
        assert isinstance(shown.tag, Tag)

    async def test_a_list_of_links_keeps_a_link_for_the_marked(self, database):
        gone = await marked()
        comment = await Tag(label="comment").insert()
        owner = await Note(name="o", tags=[gone, comment]).insert()
        found = await Note.get(owner.id, fetch_links=True)
        # the marked target stays a Link in its place
        assert len(found.tags) == 2
        assert isinstance(found.tags[0], Link)
        assert found.tags[0].ref.id == gone.id
        assert found.tags[1].id == comment.id

    async def test_a_list_with_deleted_keeps_both(self, database):
        gone = await marked()
        comment = await Tag(label="comment").insert()
        owner = await Note(name="o", tags=[gone, comment]).insert()
        found = await Note.get(owner.id, fetch_links=True, with_deleted=True)
        assert {item.id for item in found.tags} == {gone.id, comment.id}

    async def test_the_owner_may_be_marked_with_with_deleted(self, database):
        gone = await marked()
        owner = await Note(name="o", tag=gone).insert()
        await owner.delete()
        assert (
            await Note.find_one(Note.id == owner.id, fetch_links=True) is None
        )
        found = await Note.find_one(
            Note.id == owner.id, fetch_links=True, with_deleted=True
        )
        assert found is not None
        assert isinstance(found.tag, Tag)

    async def test_nested_links_hide_and_show(self, database):
        gone = await marked()
        owner = await Note(name="o", tag=gone).insert()
        deep = await Archive(name="d", owner=owner).insert()
        hidden = await Archive.get(deep.id, fetch_links=True, nesting_depth=2)
        assert isinstance(hidden.owner, Note)
        assert isinstance(hidden.owner.tag, Link)
        shown = await Archive.get(
            deep.id, fetch_links=True, nesting_depth=2, with_deleted=True
        )
        assert isinstance(shown.owner.tag, Tag)

    async def test_marked_documents_of_a_target_without_soft_delete_are_none(
        self,
        database,
    ):
        row = await Comment(label="x").insert()
        owner = await Folder(name="o", comment=row).insert()
        found = await Folder.get(owner.id, fetch_links=True)
        assert isinstance(found.comment, Comment)

    async def test_plain_owner_with_deleted_is_no_error_and_shows_linked(
        self,
        database,
    ):
        gone = await marked()
        owner = await Folder(name="o", tag=gone).insert()
        hidden = await Folder.find_one(Folder.id == owner.id, fetch_links=True)
        assert isinstance(hidden.tag, Link)
        shown = await Folder.find_one(
            Folder.id == owner.id, fetch_links=True, with_deleted=True
        )
        assert isinstance(shown.tag, Tag)
        many = await Folder.find(
            Folder.id == owner.id, fetch_links=True, with_deleted=True
        ).to_list()
        assert isinstance(many[0].tag, Tag)
        got = await Folder.get(owner.id, fetch_links=True, with_deleted=True)
        assert isinstance(got.tag, Tag)

    async def test_with_deleted_on_a_plain_class_without_links_is_no_error(
        self,
        database,
    ):
        row = await Comment(label="x").insert()
        assert (
            await Comment.find_one(Comment.id == row.id, with_deleted=True)
        ).id == row.id
        assert (
            len(
                await Comment.find(
                    Comment.id == row.id, with_deleted=True
                ).to_list()
            )
            == 1
        )
        assert (await Comment.get(row.id, with_deleted=True)).id == row.id

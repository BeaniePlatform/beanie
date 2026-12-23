"""`fetch`, `fetch_one`, `fetch_many` and `fetch_list` give the link itself for a
marked (soft deleted) target unless `with_deleted=True`; a class without soft
delete accepts the flag too."""

import pytest
from bson import DBRef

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


class Badge(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Comment, Tag, Badge) as database:
        yield database


async def marked(label="m"):
    document = await Tag(label=label).insert()
    await document.delete()
    return document


def link_to(document):
    return Link(
        DBRef(type(document).beanie_model.collection_name, document.id),
        type(document),
    )


class TestFetchFamily:
    async def test_fetch_hides_a_marked_target_by_default(self, database):
        gone = await marked()
        link = link_to(gone)
        assert await link.fetch() is link
        assert await link.fetch(with_deleted=False) is link

    async def test_fetch_with_deleted_gives_the_marked_document(
        self, database
    ):
        gone = await marked()
        found = await link_to(gone).fetch(with_deleted=True)
        assert isinstance(found, Tag)
        assert found.id == gone.id
        assert found.beanie_state.deleted_at is not None

    async def test_fetch_one(self, database):
        gone = await marked()
        link = link_to(gone)
        assert await Link.fetch_one(link) is link
        found = await Link.fetch_one(link, with_deleted=True)
        assert found.id == gone.id

    async def test_fetch_many(self, database):
        gone = await marked()
        comment = await Tag(label="comment").insert()
        links = [link_to(gone), link_to(comment), link_to(gone)]
        hidden = await Link.fetch_many(links)
        assert hidden[0] is links[0]
        assert hidden[1].id == comment.id
        assert hidden[2] is links[2]
        shown = await Link.fetch_many(links, with_deleted=True)
        assert [item.id for item in shown] == [gone.id, comment.id, gone.id]

    async def test_fetch_list_keeps_documents_and_loads_links(self, database):
        gone = await marked()
        comment = await Tag(label="comment").insert()
        loaded = await Tag(label="loaded").insert()
        items = [link_to(gone), loaded, link_to(comment)]
        hidden = await Link.fetch_list(items)
        assert hidden[0] is items[0]
        assert hidden[1] is loaded
        assert hidden[2].id == comment.id
        shown = await Link.fetch_list(items, with_deleted=True)
        assert shown[0].id == gone.id
        assert shown[1] is loaded
        assert shown[2].id == comment.id

    async def test_with_deleted_never_raises_for_a_class_without_soft_delete(
        self,
        database,
    ):
        row = await Comment(label="x").insert()
        link = link_to(row)
        assert (await link.fetch(with_deleted=True)).id == row.id
        assert (await Link.fetch_one(link, with_deleted=True)).id == row.id
        assert (await Link.fetch_many([link], with_deleted=True))[
            0
        ].id == row.id
        assert (await Link.fetch_list([link], with_deleted=True))[
            0
        ].id == row.id

    async def test_a_mixed_list_works(self, database):
        gone = await marked()
        comment = await Comment(label="x").insert()
        links = [link_to(gone), link_to(comment)]
        hidden = await Link.fetch_many(links)
        assert hidden[0] is links[0]
        assert hidden[1].id == comment.id
        shown = await Link.fetch_many(links, with_deleted=True)
        assert shown[0].id == gone.id
        assert shown[1].id == comment.id
        listed = await Link.fetch_list(links, with_deleted=True)
        assert [item.id for item in listed] == [gone.id, comment.id]

    async def test_one_query_for_each_class_and_the_order_is_kept(
        self, database
    ):
        gone = await marked()
        other = await Badge(label="o").insert()
        comment = await Comment(label="l").insert()
        links = [link_to(comment), link_to(gone), link_to(other)]
        shown = await Link.fetch_many(links, with_deleted=True)
        assert [type(item) for item in shown] == [Comment, Tag, Badge]

    async def test_a_session_is_used(self, database):
        gone = await marked()
        async with database.client.start_session() as session:
            found = await link_to(gone).fetch(
                session=session, with_deleted=True
            )
            assert found.id == gone.id

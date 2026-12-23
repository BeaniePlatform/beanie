"""A delete cascade with a bulk writer is queued as a whole when `delete()`
is called, and applied at `commit()` (row LO5): nothing is marked or removed
before. The soft documents and the owner are marked, a plain linked document
is removed, a marked linked document is left alone, and with `hard=True`
everything is removed."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Delete, SkipActionsOn, before_event
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Author(Document):
    name: str = ""


class Tag(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True


class Post(Document):
    title: str = ""
    author: Link[Author] | None = None
    tags: list[Link[Tag]] = Field(default_factory=list)

    class Settings:
        use_soft_delete = True


class RecordedPart(Document):
    name: str = ""

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def note_delete(self):
        CALLS.append(f"b-delete:{self.name}")


class RecordedWhole(Document):
    name: str = ""
    part: Link[RecordedPart] | None = None

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def note_delete(self):
        CALLS.append(f"b-delete:{self.name}")


@pytest.fixture
async def database():
    async with init(Author, Tag, Post, RecordedPart, RecordedWhole) as db:
        CALLS.clear()
        yield db
    CALLS.clear()


async def counts():
    return {
        model.__name__: await model.get_pymongo_collection().count_documents(
            {}
        )
        for model in (Author, Post, Tag)
    }


async def stored_post():
    post = Post(
        title="p",
        author=Author(name="a"),
        tags=[Tag(label="t1"), Tag(label="t2")],
    )
    await post.insert(link_rule=WriteRules.WRITE)
    return await Post.get(post.id, fetch_links=True)


async def test_the_soft_delete_waits_for_commit(database):
    stored = await stored_post()
    writer = BulkWriter()
    assert (
        await stored.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        is None
    )
    assert await counts() == {"Author": 1, "Post": 1, "Tag": 2}
    raw = await Post.get_pymongo_collection().find_one({})
    assert raw["_deleted_at"] is None
    await writer.commit()
    # the plain linked document is removed, the soft ones and the owner are
    # marked
    assert (await counts())["Author"] == 0
    for model in (Tag, Post):
        for row in await model.get_pymongo_collection().find().to_list():
            assert row["_deleted_at"] is not None
    assert (await counts())["Tag"] == 2


async def test_hard_delete_waits_for_commit(database):
    stored = await stored_post()
    writer = BulkWriter()
    assert (
        await stored.delete(
            hard=True, bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        is None
    )
    assert (await counts())["Tag"] == 2
    assert (await counts())["Post"] == 1
    await writer.commit()
    assert await counts() == {"Author": 0, "Post": 0, "Tag": 0}


async def test_a_marked_linked_document_is_left_alone(database):
    stored = await stored_post()
    await stored.tags[0].delete()
    stored = await Post.get(stored.id, fetch_links=True, with_deleted=True)
    writer = BulkWriter()
    await stored.delete(bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS)
    # owner, the plain author and the one tag that is not marked yet
    assert len(writer.operations) == 3


@pytest.mark.parametrize("method", ["delete", "hard"])
async def test_a_soft_cascade_is_queued_and_applied_at_commit(
    database, method
):
    whole = RecordedWhole(name="w", part=RecordedPart(name="p"))
    await whole.insert(link_rule=WriteRules.WRITE)
    whole = await RecordedWhole.get(whole.id, fetch_links=True)
    CALLS.clear()
    writer = BulkWriter()
    await whole.delete(
        link_rule=DeleteRules.DELETE_LINKS,
        bulk_writer=writer,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
        hard=method == "hard",
    )
    assert CALLS == []
    assert len(writer.operations) == 2
    marked = {"_deleted_at": {"$ne": None}}
    collection = RecordedPart.get_pymongo_collection()
    # nothing is changed before commit
    assert await collection.count_documents({}) == 1
    assert await collection.count_documents(marked) == 0
    await writer.commit()
    if method == "hard":
        assert await collection.count_documents({}) == 0
        assert (
            await RecordedWhole.get_pymongo_collection().count_documents({})
            == 0
        )
    else:
        assert await collection.count_documents({}) == 1
        assert await collection.count_documents(marked) == 1

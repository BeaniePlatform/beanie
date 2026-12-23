"""A linked document that two owners share is queued once on one writer. The
data was already right (one row), the queue held it twice."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tag(Document):
    label: str = ""


class Post(Document):
    title: str = ""
    tags: list[Link[Tag]] = Field(default_factory=list)


@pytest.fixture
async def database():
    async with init(Tag, Post) as database:
        yield database


def two_posts():
    tag = Tag(label="shared")
    return Post(title="p1", tags=[tag]), Post(title="p2", tags=[tag])


async def tag_rows():
    return await Tag.get_pymongo_collection().count_documents({})


async def test_insert_many_queues_a_shared_link_once(database):
    one, two = two_posts()
    async with BulkWriter() as writer:
        await Post.insert_many(
            [one, two], link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        assert len(writer.operations) == 3
    assert await tag_rows() == 1


async def test_two_insert_one_queue_a_shared_link_once(database):
    one, two = two_posts()
    async with BulkWriter() as writer:
        await Post.insert_one(
            one, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        await Post.insert_one(
            two, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        assert len(writer.operations) == 3
    assert await tag_rows() == 1


async def test_two_saves_queue_a_shared_link_once(database):
    one, two = two_posts()
    async with BulkWriter() as writer:
        await one.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        await two.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        assert len(writer.operations) == 3
    assert await tag_rows() == 1


async def test_two_replaces_queue_a_shared_link_once(database):
    one, two = two_posts()
    await one.insert(link_rule=WriteRules.WRITE)
    await two.insert()
    async with BulkWriter() as writer:
        await one.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)
        await two.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)
        assert len(writer.operations) == 3
    assert await tag_rows() == 1


async def test_a_shared_link_on_another_writer_is_queued_there(database):
    one, two = two_posts()
    first, second = BulkWriter(), BulkWriter()
    await Post.insert_one(one, bulk_writer=first, link_rule=WriteRules.WRITE)
    await Post.insert_one(two, bulk_writer=second, link_rule=WriteRules.WRITE)
    assert len(first.operations) == 2
    assert len(second.operations) == 2


async def test_after_commit_the_shared_link_can_be_queued_again(database):
    one, two = two_posts()
    writer = BulkWriter()
    await Post.insert_one(one, bulk_writer=writer, link_rule=WriteRules.WRITE)
    await writer.commit()
    await two.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    assert len(writer.operations) == 2

"""On one `BulkWriter` every different action on the same linked document is
queued, in the order of the calls. The key of the queue is the class, the id
and the action. The same action twice is still one."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Publisher(Document):
    name: str


class Author(Document):
    name: str = ""
    publisher: Link[Publisher] | None = None


@pytest.fixture
async def database():
    async with init(Publisher, Author) as database:
        yield database


async def stored_author():
    author = Author(name="a", publisher=Publisher(name="p"))
    await author.insert(link_rule=WriteRules.WRITE)
    return await Author.get(author.id, fetch_links=True)


async def test_a_save_and_then_a_delete_of_the_same_linked_document(database):
    author = await stored_author()
    author.publisher.name = "renamed"
    async with BulkWriter() as writer:
        await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        await author.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
    # both reached the database in call order: the publisher is gone
    assert await Publisher.count() == 0
    assert await Author.count() == 0


async def test_the_same_action_twice_is_still_queued_once(database):
    author = await stored_author()
    author.publisher.name = "renamed"
    writer = BulkWriter()
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    queued = len(writer.operations)
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    assert len(writer.operations) == queued + 1  # only the owner again
    await writer.commit()
    assert (await Publisher.find_one()).name == "renamed"


async def test_a_delete_and_then_a_save_ends_in_call_order(database):
    author = await stored_author()
    async with BulkWriter() as writer:
        await author.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        author.publisher.name = "back"
        await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    # the last action of the calls wins, as without a writer
    assert [p.name for p in await Publisher.find().to_list()] == ["back"]

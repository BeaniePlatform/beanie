"""Reusing a `BulkWriter` across cascade calls must not silently drop writes of
linked documents (CORE-03-01): editing a linked document between two cascades
on the same writer, reusing a writer after `commit()` or `operations.clear()`
with another queued operation, or saving a second instance of the same linked
document must persist the latest state."""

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


class Memo(Document):
    text: str = ""


class VersionedPublisher(Document):
    name: str

    class Settings:
        use_revision = True


class VersionedAuthor(Document):
    name: str = ""
    publisher: Link[VersionedPublisher] | None = None


@pytest.fixture
async def database():
    async with init(
        Publisher, Author, Memo, VersionedPublisher, VersionedAuthor
    ) as database:
        yield database


async def _stored_author() -> Author:
    author = Author(name="Ada", publisher=Publisher(name="OldPress"))
    await author.insert(link_rule=WriteRules.WRITE)
    loaded = await Author.get(author.id, fetch_links=True)
    assert loaded is not None
    return loaded


async def test_editing_linked_document_between_two_saves_on_same_writer_persists_update(
    database,
) -> None:
    author = await _stored_author()
    assert isinstance(author.publisher, Publisher)
    writer = BulkWriter()

    author.publisher.name = "FirstPress"
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)

    author.publisher.name = "SecondPress"
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)

    await writer.commit()
    stored = await Publisher.get(author.publisher.id)
    assert stored is not None
    assert stored.name == "SecondPress"


async def test_editing_linked_document_between_two_replaces_on_same_writer_persists_update(
    database,
) -> None:
    author = await _stored_author()
    assert isinstance(author.publisher, Publisher)
    writer = BulkWriter()

    author.publisher.name = "FirstPress"
    await author.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)

    author.publisher.name = "SecondPress"
    await author.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)

    await writer.commit()
    stored = await Publisher.get(author.publisher.id)
    assert stored is not None
    assert stored.name == "SecondPress"


async def test_reusing_writer_after_commit_with_other_queued_operation_persists_linked_update(
    database,
) -> None:
    author = await _stored_author()
    assert isinstance(author.publisher, Publisher)
    writer = BulkWriter()

    author.publisher.name = "FirstPress"
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    await writer.commit()

    await Memo.insert_one(Memo(text="unrelated"), bulk_writer=writer)
    author.publisher.name = "SecondPress"
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    await writer.commit()

    stored = await Publisher.get(author.publisher.id)
    assert stored is not None
    assert stored.name == "SecondPress"
    assert await Memo.count() == 1


async def test_reusing_writer_after_clear_with_other_queued_operation_persists_linked_insert(
    database,
) -> None:
    publisher = Publisher(name="FreshPress")
    author = Author(name="Ada", publisher=publisher)
    writer = BulkWriter()

    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    writer.operations.clear()

    await Memo.insert_one(Memo(text="unrelated"), bulk_writer=writer)
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    await writer.commit()

    stored = await Publisher.get(publisher.id)
    assert stored is not None
    assert stored.name == "FreshPress"
    assert await Memo.count() == 1


async def test_reusing_writer_for_separate_instance_of_same_linked_document_persists_update(
    database,
) -> None:
    author = await _stored_author()
    first = await Author.get(author.id, fetch_links=True)
    second = await Author.get(author.id, fetch_links=True)
    assert first is not None
    assert second is not None
    assert isinstance(first.publisher, Publisher)
    assert isinstance(second.publisher, Publisher)

    writer = BulkWriter()
    first.publisher.name = "FirstPress"
    await first.save(bulk_writer=writer, link_rule=WriteRules.WRITE)

    second.publisher.name = "SecondPress"
    await second.save(bulk_writer=writer, link_rule=WriteRules.WRITE)

    await writer.commit()
    stored = await Publisher.get(first.publisher.id)
    assert stored is not None
    assert stored.name == "SecondPress"


async def test_two_delete_cascades_of_shared_linked_document_queue_delete_once(
    database,
) -> None:
    publisher = Publisher(name="SharedPress")
    first = Author(name="Ada", publisher=publisher)
    second = Author(name="Grace", publisher=publisher)
    await first.insert(link_rule=WriteRules.WRITE)
    await second.insert()

    loaded_first = await Author.get(first.id, fetch_links=True)
    loaded_second = await Author.get(second.id, fetch_links=True)
    assert loaded_first is not None
    assert loaded_second is not None

    async with BulkWriter() as writer:
        await loaded_first.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        await loaded_second.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        assert len(writer.operations) == 3

    assert await Publisher.count() == 0
    assert await Author.count() == 0


async def test_save_delete_then_save_of_same_linked_document_keeps_final_save(
    database,
) -> None:
    author = await _stored_author()
    assert isinstance(author.publisher, Publisher)
    writer = BulkWriter()

    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    await author.delete(bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS)
    await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)

    await writer.commit()
    stored = await Publisher.get(author.publisher.id)
    assert stored is not None
    assert stored.name == "OldPress"


async def test_two_owners_sharing_unchanged_versioned_link_queue_once_and_commit(
    database,
) -> None:
    publisher = VersionedPublisher(name="SharedVersioned")
    first = VersionedAuthor(name="Ada", publisher=publisher)
    second = VersionedAuthor(name="Grace", publisher=publisher)
    await first.insert(link_rule=WriteRules.WRITE)
    await second.insert()

    loaded_first = await VersionedAuthor.get(first.id, fetch_links=True)
    loaded_second = await VersionedAuthor.get(second.id, fetch_links=True)
    assert loaded_first is not None
    assert loaded_second is not None

    async with BulkWriter() as writer:
        await loaded_first.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        await loaded_second.save(
            bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        assert len(writer.operations) == 3

    stored = await VersionedPublisher.get(publisher.id)
    assert stored is not None
    assert stored.name == "SharedVersioned"

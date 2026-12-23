import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import DatabaseMismatchError
from tests.support.bulk_writer import WriteCommandLog
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


class Book(Document):
    title: str


class Author(Document):
    name: str


class ExternalRecord(Document):
    code: str


async def test_multi_collection_writes_succeed_and_cross_database_raises() -> (
    None
):
    async with init(Book, Author):
        writer = BulkWriter()
        await Book.insert_one(Book(title="Dune"), bulk_writer=writer)
        await Author.insert_one(Author(name="Herbert"), bulk_writer=writer)
        result = await writer.commit()

        books = await Book.find_all().to_list()
        authors = await Author.find_all().to_list()
        assert len(books) == 1
        assert books[0].title == "Dune"
        assert len(authors) == 1
        assert authors[0].name == "Herbert"
        assert result.by_collection["Book"]["inserted_count"] == 1
        assert result.by_collection["Author"]["inserted_count"] == 1

    async with (
        scratch_database("bulk_primary") as primary_db,
        scratch_database("bulk_other") as other_db,
    ):
        await init_on(primary_db, Book)
        await init_on(other_db, ExternalRecord)

        writer = BulkWriter()
        await Book.insert_one(Book(title="Primary"), bulk_writer=writer)
        with pytest.raises(DatabaseMismatchError) as exc_info:
            await ExternalRecord.insert_one(
                ExternalRecord(code="ext-1"), bulk_writer=writer
            )

        message = str(exc_info.value)
        assert primary_db.name in message
        assert "add_database" in message
        assert len(writer.operations) == 1

        await writer.commit()
        assert len(await Book.find_all().to_list()) == 1
        assert await ExternalRecord.find_all().to_list() == []


async def test_bypass_document_validation_and_comment_are_forwarded() -> None:
    log = WriteCommandLog()
    async with scratch_database("bulk_options", listeners=[log]) as database:
        await init_on(database, Book)
        log.clear()

        writer = BulkWriter(
            bypass_document_validation=True,
            comment="bulk-tag",
        )
        await Book.insert_one(Book(title="Validated"), bulk_writer=writer)
        await writer.commit()

        assert len(log.commands) == 1
        command_name, command = log.commands[0]
        assert command_name in {"insert", "bulkWrite"}
        assert command["bypassDocumentValidation"] is True
        assert command["comment"] == "bulk-tag"

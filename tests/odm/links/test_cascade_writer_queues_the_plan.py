"""A cascade with a `BulkWriter`: the plan is made at the call, every document
of it goes into the writer, and the writes are sent at `commit()`: linked
documents first, the owner, then back-linked documents. Before `commit()`
nothing is written, ids are set at the call and the before hooks have run."""

from typing import Annotated

import pytest
from bson import ObjectId
from pydantic import Field
from pymongo import monitoring
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.fields import BackLink, DeleteRules, Indexed, Link, WriteRules
from tests.support.database import init, require_replica_set

pytestmark = pytest.mark.feature

SEEN: list[tuple[str, object]] = []


class Publisher(Document):
    name: Annotated[str, Indexed(unique=True)]


class Author(Document):
    name: str = ""
    publisher: Link[Publisher] | None = None
    books: list[BackLink["Book"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class Book(Document):
    title: Annotated[str, Indexed(unique=True)]
    author: Link[Author] | None = None

    @before_event(Insert)
    def note_before_insert(self):
        SEEN.append(("book-before-insert", self.id))

    @after_event(Insert)
    def note_after_insert(self):
        SEEN.append(("book-after-insert", self.id))

    @before_event(Delete)
    def refuse_the_bad_one(self):
        if self.title == "bad":
            raise ValueError("a book with this title cannot be deleted")


class Tag(Document):
    label: str = ""


class Post(Document):
    title: str = ""
    author: Link[Author] | None = None
    tags: list[Link[Tag]] = Field(default_factory=list)


class WriteLog(monitoring.CommandListener):
    """A real command listener of the driver: the writes that go to the
    database of the running test, in the order they are sent, one entry
    `(kind, id)` for each, also when the client sends them as one bulk
    write."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sent: list[tuple[str, object]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        command = event.command
        if event.command_name == "bulkWrite":
            namespaces = [info["ns"] for info in command["nsInfo"]]
            for op in command["ops"]:
                kind = next(
                    k for k in ("insert", "update", "delete") if k in op
                )
                if not namespaces[op[kind]].startswith(f"{self.database}."):
                    continue
                if kind == "insert":
                    self.sent.append((kind, op["document"]["_id"]))
                else:
                    self.sent.append((kind, op["filter"]["_id"]))
        elif event.database_name == self.database:
            if event.command_name == "insert":
                for document in command["documents"]:
                    self.sent.append(("insert", document["_id"]))
            elif event.command_name == "update":
                for update in command["updates"]:
                    self.sent.append(("update", update["q"]["_id"]))
            elif event.command_name == "delete":
                for delete in command["deletes"]:
                    self.sent.append(("delete", delete["q"]["_id"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


log = WriteLog()
monitoring.register(log)

EMPTY = {"Publisher": 0, "Author": 0, "Book": 0}


@pytest.fixture
async def database():
    SEEN.clear()
    async with init(Publisher, Author, Book) as database:
        log.database = database.name
        log.sent.clear()
        yield database
    SEEN.clear()


@pytest.fixture
async def post_database():
    SEEN.clear()
    async with init(Publisher, Author, Book, Tag, Post) as database:
        log.database = database.name
        log.sent.clear()
        yield database
    SEEN.clear()


def new_author(name="a", books=("b1", "b2"), publisher="p"):
    author = Author(
        name=name,
        publisher=Publisher(name=publisher) if publisher else None,
        books=[Book(title=title) for title in books],
    )
    for book in author.books:
        book.author = author
    return author


async def stored_author():
    """An author with a publisher and two books, fetched with the links."""
    author = new_author()
    await author.insert(link_rule=WriteRules.WRITE)
    return await Author.get(author.id, fetch_links=True)


async def stored_post():
    author = new_author(books=(), publisher=None)
    post = Post(
        title="p",
        author=author,
        tags=[Tag(label="t1"), Tag(label="t2")],
    )
    await post.insert(link_rule=WriteRules.WRITE)
    return await Post.get(post.id, fetch_links=True)


async def counts(*more):
    """The number of rows of each model of the writers' base set, and of the
    models named in `more`."""
    return {
        model.__name__: await model.get_pymongo_collection().count_documents(
            {}
        )
        for model in (Publisher, Author, Book, *more)
    }


def sent_ids(kind=None):
    """The ids of the writes the database received, in order."""
    return [id_ for sent, id_ in log.sent if kind in (None, sent)]


# insert_one -------------------------------------------------------------------


async def test_insert_one_with_write_queues_the_whole_cascade(database):
    writer = BulkWriter()
    author = new_author()
    assert (
        await Author.insert_one(
            author, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        is author
    )
    # nothing is in the database before commit
    assert await counts() == EMPTY
    assert len(writer.operations) == 4
    log.sent.clear()
    await writer.commit()
    # the order of the plan: forward link, owner, back links
    first, second = author.books
    assert sent_ids() == [
        author.publisher.id,
        author.id,
        first.id,
        second.id,
    ]
    assert await counts() == {**EMPTY, "Publisher": 1, "Author": 1, "Book": 2}
    stored = await Book.get(first.id, fetch_links=True)
    assert stored.author.id == author.id
    stored_owner = await Author.get(author.id, fetch_links=True)
    assert stored_owner.publisher.name == "p"


async def test_the_ids_are_set_when_queued_and_hooks_see_them(database):
    writer = BulkWriter()
    author = new_author(books=("b1",))
    await Author.insert_one(
        author, bulk_writer=writer, link_rule=WriteRules.WRITE
    )
    book = author.books[0]
    assert isinstance(author.publisher.id, ObjectId)
    assert isinstance(author.id, ObjectId)
    # the before action runs when the insert is queued, the after action
    # when the database has applied it
    assert [name for name, _ in SEEN] == ["book-before-insert"]
    await writer.commit()
    assert [name for name, _ in SEEN] == [
        "book-before-insert",
        "book-after-insert",
    ]
    # the id is made when the insert is queued: the after action sees it
    assert [seen_id for _, seen_id in SEEN] == [None, book.id]


async def test_depth_two_goes_in_the_order_of_the_plan(database):
    writer = BulkWriter()
    book = Book(title="t", author=new_author(books=()))
    await Book.insert_one(book, bulk_writer=writer, link_rule=WriteRules.WRITE)
    log.sent.clear()
    await writer.commit()
    assert sent_ids() == [
        book.author.publisher.id,
        book.author.id,
        book.id,
    ]
    assert (await counts())["Book"] == 1


async def test_the_same_document_twice_is_queued_once(post_database):
    writer = BulkWriter()
    tag = Tag(label="x")
    post = Post(title="p", tags=[tag, tag])
    await Post.insert_one(post, bulk_writer=writer, link_rule=WriteRules.WRITE)
    assert len(writer.operations) == 2
    await writer.commit()
    assert sent_ids() == [tag.id, post.id]


async def test_two_unsaved_documents_with_equal_fields_are_two_rows(
    post_database,
):
    # equal fields and no id yet: two documents, not one
    writer = BulkWriter()
    first = Tag(label="same")
    second = Tag(label="same")
    post = Post(title="p", tags=[first, second])
    await Post.insert_one(post, bulk_writer=writer, link_rule=WriteRules.WRITE)
    assert len(writer.operations) == 3
    assert first.id != second.id
    await writer.commit()
    assert sent_ids() == [first.id, second.id, post.id]
    assert (await counts(Tag))["Tag"] == 2


async def test_a_cycle_ends(database):
    writer = BulkWriter()
    author = new_author(books=("b1",))
    author.books[0].author = author
    await Author.insert_one(
        author, bulk_writer=writer, link_rule=WriteRules.WRITE
    )
    assert len(writer.operations) == 3


async def test_an_error_in_a_before_action_queues_nothing(database):
    stored = await stored_author()
    writer = BulkWriter()
    stored.books[0].title = "bad"
    with pytest.raises(ValueError):
        await stored.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
    assert len(writer.operations) == 0
    assert (await counts())["Book"] == 2


async def test_skip_actions_on_reaches_the_linked_documents(database):
    writer = BulkWriter()
    await Author.insert_one(
        new_author(books=("b1",)),
        bulk_writer=writer,
        link_rule=WriteRules.WRITE,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert SEEN == []
    assert len(writer.operations) == 3


# replace ----------------------------------------------------------------------


async def test_replace_with_write_queues_the_whole_cascade(database):
    stored = await stored_author()
    stored.name = "changed"
    stored.publisher.name = "changed-p"
    stored.books[0].title = "changed-b"
    writer = BulkWriter()
    assert (
        await stored.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)
        is stored
    )
    # nothing is changed before commit
    before = await Author.get(stored.id, fetch_links=True)
    assert before.name == "a"
    assert before.publisher.name == "p"
    assert len(writer.operations) == 4
    await writer.commit()
    after = await Author.get(stored.id, fetch_links=True)
    assert after.name == "changed"
    assert after.publisher.name == "changed-p"
    assert sorted(book.title for book in after.books) == ["b2", "changed-b"]


async def test_replace_with_write_inserts_a_new_linked_document(database):
    stored = await stored_author()
    stored.books.append(Book(title="b3"))
    writer = BulkWriter()
    await stored.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)
    assert (await counts())["Book"] == 2
    await writer.commit()
    assert (await counts())["Book"] == 3


# save -------------------------------------------------------------------------


async def test_save_with_write_on_a_new_owner_queues_the_whole_cascade(
    database,
):
    writer = BulkWriter()
    author = new_author()
    assert (
        await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        is author
    )
    assert await counts() == EMPTY
    log.sent.clear()
    await writer.commit()
    first, second = author.books
    assert sent_ids() == [
        author.publisher.id,
        author.id,
        first.id,
        second.id,
    ]
    assert await counts() == {**EMPTY, "Publisher": 1, "Author": 1, "Book": 2}
    stored = await Book.get(first.id, fetch_links=True)
    assert stored.author.id == author.id


async def test_save_with_write_on_an_existing_owner(database):
    stored = await stored_author()
    stored.name = "changed"
    stored.publisher.name = "changed-p"
    stored.books[0].title = "changed-b"
    stored.books.append(Book(title="b3", author=stored))
    writer = BulkWriter()
    await stored.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    before = await Author.get(stored.id, fetch_links=True)
    assert before.name == "a"
    assert before.publisher.name == "p"
    assert (await counts())["Book"] == 2
    assert len(writer.operations) == 5
    await writer.commit()
    after = await Author.get(stored.id, fetch_links=True)
    assert after.name == "changed"
    assert after.publisher.name == "changed-p"
    assert sorted(book.title for book in after.books) == [
        "b2",
        "b3",
        "changed-b",
    ]


async def test_save_with_a_writer_and_no_rule_queues_only_the_owner(database):
    writer = BulkWriter()
    author = new_author(publisher=None, books=())
    await author.save(bulk_writer=writer)
    assert len(writer.operations) == 1
    assert isinstance(author.id, ObjectId)
    await writer.commit()
    assert sent_ids() == [author.id]
    assert await counts() == {**EMPTY, "Author": 1}


# delete -----------------------------------------------------------------------


async def test_the_plain_delete_waits_for_commit(database):
    stored = await stored_author()
    writer = BulkWriter()
    assert (
        await stored.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        is None
    )
    # the linked documents are not removed at once
    assert await counts() == {
        **EMPTY,
        "Publisher": 1,
        "Author": 1,
        "Book": 2,
    }
    assert len(writer.operations) == 4
    await writer.commit()
    assert await counts() == EMPTY


async def test_hard_delete_waits_for_commit(post_database):
    stored = await stored_post()
    writer = BulkWriter()
    assert (
        await stored.delete(
            hard=True, bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        is None
    )
    assert (await counts(Tag))["Tag"] == 2
    assert (await counts(Post))["Post"] == 1
    await writer.commit()
    assert await counts(Tag, Post) == {**EMPTY, "Tag": 0, "Post": 0}


# failure at commit ------------------------------------------------------------


async def test_a_failure_in_the_middle_keeps_the_rest_queued(database):
    writer = BulkWriter()
    author = new_author(books=("same", "same", "other"))
    await Author.insert_one(
        author, bulk_writer=writer, link_rule=WriteRules.WRITE
    )
    with pytest.raises(OperationFailure):
        await writer.commit()
    # what was applied stays applied: the publisher, the author, one book
    counted = await counts()
    assert counted["Publisher"] == 1
    assert counted["Author"] == 1
    assert counted["Book"] == 1
    # the failing book and the one after it stay in the writer
    assert len(writer.operations) == 2


@pytest.mark.replica_set
async def test_a_cascade_in_a_transaction_is_all_or_nothing(database):
    await require_replica_set(database.client)
    async with database.client.start_session() as session:
        writer = BulkWriter(session=session)
        await Author.insert_one(
            new_author(books=("same", "same")),
            bulk_writer=writer,
            link_rule=WriteRules.WRITE,
        )
        with pytest.raises(OperationFailure):
            async with await session.start_transaction():
                await writer.commit()
    assert await counts() == EMPTY

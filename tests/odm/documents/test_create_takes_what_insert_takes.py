"""`create()` takes everything `insert()` takes: `link_rule`, `session`,
`skip_actions` and `skip_actions_on`."""

import inspect

import pytest

from beanie import Document
from beanie.actions import (
    Insert,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

SEEN: list[str] = []


class Shelf(Document):
    label: str = ""


class Book(Document):
    title: str = ""
    shelf: Link[Shelf] | None = None

    @before_event(Insert)
    def note_before_insert(self):
        SEEN.append("before_insert")

    @after_event(Insert)
    def note_after_insert(self):
        SEEN.append("after_insert")


@pytest.fixture
async def database():
    async with init(Shelf, Book) as database:
        SEEN.clear()
        yield database
    SEEN.clear()


def test_create_takes_the_parameters_of_insert():
    insert = set(inspect.signature(Book.insert).parameters) - {"self"}
    create = set(inspect.signature(Book.create).parameters) - {"self"}

    assert create == insert
    assert {
        "bulk_writer",
        "link_rule",
        "session",
        "skip_actions",
        "skip_actions_on",
    } <= create


async def test_create_writes_the_loaded_links_with_link_rule(database):
    book = Book(title="a", shelf=Shelf(label="s"))

    await book.create(link_rule=WriteRules.WRITE)

    assert book.shelf.id is not None
    assert await Shelf.find_all().count() == 1


async def test_create_without_link_rule_leaves_the_links_alone(database):
    book = Book(title="a")

    await book.create()

    assert await Shelf.find_all().count() == 0
    assert await Book.find_all().count() == 1


async def test_create_skips_the_hooks_of_skip_actions_on(database):
    await Book(title="a").create(skip_actions_on=SkipActionsOn.OWNER)

    assert SEEN == []


async def test_create_skips_the_listed_hooks(database):
    await Book(title="a").create(skip_actions=["note_after_insert"])

    assert SEEN == ["before_insert"]


async def test_create_with_bulk_writer_queues_and_returns_self(database):
    shelf = Shelf(label="queued-shelf")
    book = Book(title="queued", shelf=shelf)
    async with BulkWriter() as writer:
        returned = await book.create(
            bulk_writer=writer,
            link_rule=WriteRules.WRITE,
            skip_actions=["note_after_insert"],
        )
        assert returned is book
        assert book.id is not None
        assert shelf.id is not None
        assert await Book.get(book.id) is None
        assert await Shelf.get(shelf.id) is None

    assert SEEN == ["before_insert"]
    stored_book = await Book.get(book.id)
    stored_shelf = await Shelf.get(shelf.id)
    assert stored_book is not None
    assert stored_book.title == "queued"
    assert stored_shelf is not None
    assert stored_shelf.label == "queued-shelf"


async def test_insert_with_bulk_writer_queues_links_and_returns_self(database):
    shelf = Shelf(label="insert-shelf")
    book = Book(title="inserted", shelf=shelf)
    async with BulkWriter() as writer:
        returned = await book.insert(
            bulk_writer=writer,
            link_rule=WriteRules.WRITE,
            skip_actions_on=SkipActionsOn.OWNER,
        )
        assert returned is book
        assert book.id is not None
        assert shelf.id is not None
        assert await Book.get(book.id) is None

    assert SEEN == []
    assert await Book.get(book.id) is not None
    assert await Shelf.get(shelf.id) is not None

"""The shape of a cascade (row L15): which documents a cascade reaches, in
which order they are written and with which hooks. A document met twice is
handled once, `None`, an empty list and a link that is not loaded are
skipped, a cycle ends, the cascade goes as deep as the links go, a hook may
change links before they are walked. Seen from outside: the rows that are
written, the order of the insert commands and the log of the hooks."""

import pytest
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Save,
    Update,
    before_event,
)
from beanie.fields import BackLink, DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Publisher(Document):
    name: str = ""

    @before_event(Insert)
    def note_insert(self):
        CALLS.append(f"insert:{self.name}")

    @before_event(Save)
    def note_save(self):
        CALLS.append(f"save:{self.name}")

    @before_event(Update)
    def note_update(self):
        CALLS.append(f"update:{self.name}")

    @before_event(Replace)
    def note_replace(self):
        CALLS.append(f"replace:{self.name}")

    @before_event(Delete)
    def note_delete(self):
        CALLS.append(f"delete:{self.name}")


class Author(Document):
    name: str = ""
    publisher: Link[Publisher] | None = None
    books: list[BackLink["Book"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )

    @before_event(Insert, Delete)
    def note(self):
        CALLS.append(f"author:{self.name}")


class Book(Document):
    title: str = ""
    author: Link[Author] | None = None
    editors: list[Link[Publisher]] = Field(default_factory=list)

    @before_event(Insert, Delete)
    def note(self):
        CALLS.append(f"book:{self.title}")


class Loop(Document):
    name: str = ""
    friend: Link["Loop"] | None = None


class Hooked(Document):
    name: str = ""
    child: Link["Hooked"] | None = None

    @before_event(Insert)
    def attach(self):
        if self.name == "middle":
            self.child = Hooked(name="added")


class InsertRecorder(monitoring.CommandListener):
    """A real command listener of the driver: the insert commands that go to
    the database of the running test, as (collection, ids) in the order
    they were sent."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sent: list[tuple[str, list]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "insert"
        ):
            self.sent.append(
                (
                    event.command["insert"],
                    [row["_id"] for row in event.command["documents"]],
                )
            )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = InsertRecorder()
monitoring.register(recorder)


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


@pytest.fixture
async def database():
    async with init(Publisher, Author, Book) as database:
        yield database


@pytest.fixture
async def loop_database():
    async with init(Loop) as database:
        yield database


@pytest.fixture
async def hooked_database():
    async with init(Hooked) as database:
        yield database


def record_inserts(database):
    recorder.database = database.name
    recorder.sent.clear()
    return recorder.sent


@pytest.fixture
def inserts(database):
    return record_inserts(database)


@pytest.fixture
def loop_inserts(loop_database):
    return record_inserts(loop_database)


@pytest.fixture
def hooked_inserts(hooked_database):
    return record_inserts(hooked_database)


def written_ids(inserts) -> list:
    return [i for _, ids in inserts for i in ids]


async def count(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def test_the_linked_documents_are_written_first_then_the_owner_then_the_back_linked(
    database, inserts
):
    publisher = Publisher(name="pub")
    book = Book(title="b1")
    author = Author(name="au", publisher=publisher, books=[book])
    await author.insert(link_rule=WriteRules.WRITE)
    assert [collection for collection, _ in inserts] == [
        "Publisher",
        "Author",
        "Book",
    ]
    assert written_ids(inserts) == [publisher.id, author.id, book.id]


async def test_a_delete_cascade_removes_every_loaded_document(database):
    author = Author(name="au", publisher=Publisher(name="pub"))
    author.books = [Book(title="b1", author=author)]
    await author.insert(link_rule=WriteRules.WRITE)
    loaded = await Author.get(author.id, fetch_links=True)
    CALLS.clear()
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert sorted(CALLS) == sorted(["delete:pub", "book:b1", "author:au"])
    assert await count(Publisher) == 0
    assert await count(Book) == 0
    assert await count(Author) == 0


async def test_a_new_linked_document_is_inserted_and_a_stored_one_is_saved(
    database,
):
    saved = await Publisher(name="old").insert()
    CALLS.clear()
    book = Book(title="b", editors=[saved, Publisher(name="new")])
    await book.save(link_rule=WriteRules.WRITE)
    assert CALLS == ["save:old", "insert:new"]
    assert await count(Publisher) == 2


async def test_in_a_replace_a_stored_linked_document_is_replaced_and_a_new_one_inserted(
    database,
):
    saved = await Publisher(name="old").insert()
    book = await Book(title="b").insert()
    book.editors = [saved, Publisher(name="new")]
    CALLS.clear()
    await book.replace(link_rule=WriteRules.WRITE)
    assert CALLS == ["replace:old", "insert:new"]
    assert await count(Publisher) == 2


async def test_a_hard_delete_cascade_removes_the_linked_document(database):
    book = Book(title="b", editors=[Publisher(name="p")])
    await book.insert(link_rule=WriteRules.WRITE)
    loaded = await Book.get(book.id, fetch_links=True)
    CALLS.clear()
    await loaded.delete(hard=True, link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == ["book:b", "delete:p"]
    assert await count(Publisher) == 0


async def test_a_link_that_is_not_loaded_is_not_touched(database):
    saved = await Publisher(name="p").insert()
    book = await Book(title="b", editors=[saved]).insert()
    fresh = await Book.get(book.id)
    assert isinstance(fresh.editors[0], Link)
    CALLS.clear()
    await fresh.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == ["book:b"]
    assert await count(Publisher) == 1
    assert await count(Book) == 0


async def test_an_optional_none_and_an_empty_list_are_skipped(database):
    author = Author(name="au", publisher=None, books=[])
    await author.insert(link_rule=WriteRules.WRITE)
    assert CALLS == ["author:au"]
    assert await count(Author) == 1
    assert await count(Publisher) == 0
    assert await count(Book) == 0


async def test_the_same_document_twice_is_handled_once(database):
    publisher = Publisher(name="p")
    book = Book(title="b", editors=[publisher, publisher])
    await book.insert(link_rule=WriteRules.WRITE)
    assert CALLS.count("insert:p") == 1
    assert await count(Publisher) == 1


async def test_the_same_stored_document_twice_is_handled_once(database):
    saved = await Publisher(name="p").insert()
    twin = await Publisher.get(saved.id)
    CALLS.clear()
    book = Book(title="b", editors=[saved, twin])
    await book.save(link_rule=WriteRules.WRITE)
    assert CALLS == ["save:p"]


async def test_a_cycle_ends_and_the_owner_is_not_repeated(
    loop_database, loop_inserts
):
    first = Loop(name="one")
    second = Loop(name="two", friend=first)
    first.friend = second
    await first.insert(link_rule=WriteRules.WRITE)
    assert written_ids(loop_inserts) == [second.id, first.id]
    assert await count(Loop) == 2


async def test_a_chain_of_depth_three_writes_every_level(
    loop_database, loop_inserts
):
    c = Loop(name="c")
    b = Loop(name="b", friend=c)
    a = Loop(name="a", friend=b)
    owner = Loop(name="owner", friend=a)
    await owner.insert(link_rule=WriteRules.WRITE)
    assert written_ids(loop_inserts) == [c.id, b.id, a.id, owner.id]
    loaded = await Loop.get(owner.id, fetch_links=True, nesting_depth=3)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await count(Loop) == 0


async def test_a_document_reached_forward_and_back_is_written_once(
    database, inserts
):
    author = Author(name="au")
    book = Book(title="b", author=author)
    author.books = [book]
    await author.insert(link_rule=WriteRules.WRITE)
    assert written_ids(inserts) == [author.id, book.id]
    assert CALLS == ["author:au", "book:b"]


async def test_the_hooks_of_the_linked_documents_run_once_each(database):
    book = Book(
        title="b", editors=[Publisher(name="p1"), Publisher(name="p2")]
    )
    await book.save(link_rule=WriteRules.WRITE)
    # a new linked document gets only the Insert hooks
    assert CALLS == ["insert:p1", "insert:p2"]


async def test_a_stored_linked_document_runs_the_save_hooks(database):
    saved = await Publisher(name="p").insert()
    book = Book(title="b", editors=[saved])
    CALLS.clear()
    await book.save(link_rule=WriteRules.WRITE)
    assert CALLS == ["save:p"]


async def test_the_replace_and_delete_hooks_of_a_linked_document(database):
    saved = await Publisher(name="p").insert()
    book = await Book(title="b", editors=[saved]).insert()
    CALLS.clear()
    await book.replace(link_rule=WriteRules.WRITE)
    assert CALLS == ["replace:p"]
    CALLS.clear()
    loaded = await Book.get(book.id, fetch_links=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == ["book:b", "delete:p"]


async def test_a_delete_cascade_runs_the_hook_of_the_owner_before_those_of_the_back_linked(
    database,
):
    author = Author(name="au")
    author.books = [Book(title="b", author=author)]
    await author.insert(link_rule=WriteRules.WRITE)
    loaded = await Author.get(author.id, fetch_links=True)
    CALLS.clear()
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == ["author:au", "book:b"]


async def test_a_hook_may_change_links_before_they_are_walked(
    hooked_database, hooked_inserts
):
    middle = Hooked(name="middle")
    owner = Hooked(name="owner", child=middle)
    await owner.insert(link_rule=WriteRules.WRITE)
    assert await count(Hooked) == 3
    assert [i for i in written_ids(hooked_inserts)][-2:] == [
        middle.id,
        owner.id,
    ]
    assert middle.child.id is not None


async def test_two_unsaved_documents_with_equal_fields_are_two_documents(
    database, inserts
):
    first = Publisher(name="same")
    second = Publisher(name="same")
    book = Book(title="b", editors=[first, second])
    await book.insert(link_rule=WriteRules.WRITE)
    assert written_ids(inserts) == [first.id, second.id, book.id]
    assert first.id != second.id
    assert await count(Publisher) == 2

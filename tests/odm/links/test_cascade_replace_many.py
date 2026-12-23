"""`replace_many(..., link_rule=WriteRules.WRITE)` writes the linked documents
too, checks everything before writing, and works on a writer. A linked class
that uses a revision is replaced when its revision is current and refused when
it moved on."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    Insert,
    Replace,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import ReplaceError, RevisionConflictError
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

SEEN: list[tuple[str, object]] = []


class Publisher(Document):
    name: str


class Author(Document):
    name: str = ""
    publisher: Link[Publisher] | None = None
    books: list[BackLink["Book"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class Book(Document):
    title: str
    author: Link[Author] | None = None

    @before_event(Insert)
    def note_before_insert(self):
        SEEN.append(("book-before-insert", self.id))

    @after_event(Insert)
    def note_after_insert(self):
        SEEN.append(("book-after-insert", self.id))


class RevPart(Document):
    note: str = ""

    class Settings:
        use_revision = True


class RevWhole(Document):
    name: str = ""
    part: Link[RevPart] | None = None


class HookedPart(Document):
    note: str = ""

    @before_event(Replace)
    def note_before_replace(self):
        SEEN.append(("part-before-replace", self.note))

    @after_event(Replace)
    def note_after_replace(self):
        SEEN.append(("part-after-replace", self.note))


class HookedOwner(Document):
    name: str = ""
    part: Link[HookedPart] | None = None

    @before_event(Replace)
    def note_before_replace(self):
        SEEN.append(("owner-before-replace", self.name))

    @after_event(Replace)
    def note_after_replace(self):
        SEEN.append(("owner-after-replace", self.name))


@pytest.fixture
async def database():
    SEEN.clear()
    async with init(Publisher, Author, Book) as database:
        yield database
    SEEN.clear()


@pytest.fixture
async def revision_database():
    SEEN.clear()
    async with init(RevPart, RevWhole) as database:
        yield database
    SEEN.clear()


@pytest.fixture
async def hooked_database():
    SEEN.clear()
    async with init(HookedPart, HookedOwner) as database:
        yield database
    SEEN.clear()


async def two_stored_authors():
    """Two authors, each with a publisher, fetched with the links."""
    ids = []
    for number in (1, 2):
        author = Author(
            name=f"a{number}", publisher=Publisher(name=f"p{number}")
        )
        await author.insert(link_rule=WriteRules.WRITE)
        ids.append(author.id)
    return [await Author.get(one, fetch_links=True) for one in ids]


async def stored_publishers():
    rows = await Publisher.find().sort("name").to_list()
    return [row.name for row in rows]


# replace_many with link_rule=WRITE --------------------------------------------


async def test_replace_many_with_write_writes_the_linked_documents(database):
    first, second = await two_stored_authors()
    first.name, second.name = "b1", "b2"
    first.publisher.name, second.publisher.name = "q1", "q2"
    await Author.replace_many([first, second], link_rule=WriteRules.WRITE)
    assert await stored_publishers() == ["q1", "q2"]
    rows = await Author.find().sort("name").to_list()
    assert [row.name for row in rows] == ["b1", "b2"]


async def test_replace_many_without_the_rule_leaves_the_linked_alone(database):
    first, second = await two_stored_authors()
    first.name = "b1"
    first.publisher.name = "q1"
    await Author.replace_many([first, second])
    assert await stored_publishers() == ["p1", "p2"]
    assert (await Author.get(first.id)).name == "b1"


async def test_replace_many_with_write_and_a_writer_waits_for_commit(database):
    first, second = await two_stored_authors()
    first.name = "b1"
    first.publisher.name = "q1"
    second.publisher.name = "q2"
    writer = BulkWriter()
    await Author.replace_many(
        [first, second], link_rule=WriteRules.WRITE, bulk_writer=writer
    )
    assert await stored_publishers() == ["p1", "p2"], "nothing before commit"
    assert (await Author.get(first.id)).name == "a1"
    assert len(writer.operations) == 4
    await writer.commit()
    assert await stored_publishers() == ["q1", "q2"]
    assert (await Author.get(first.id)).name == "b1"


async def test_replace_many_with_write_inserts_a_new_linked_document_once(
    database,
):
    first, second = await two_stored_authors()
    book = Book(title="new")
    first.books.append(book)
    writer = BulkWriter()
    await Author.replace_many(
        [first, second], link_rule=WriteRules.WRITE, bulk_writer=writer
    )
    assert [kind for kind, _ in SEEN] == ["book-before-insert"]
    assert await Book.find().count() == 0
    await writer.commit()
    assert await Book.find().count() == 1
    assert [kind for kind, _ in SEEN] == [
        "book-before-insert",
        "book-after-insert",
    ]


async def test_replace_many_with_write_checks_everything_before_writing(
    database,
):
    first, second = await two_stored_authors()
    first.publisher.name = "q1"
    second.id = None
    with pytest.raises(
        ReplaceError, match="A Author without an id cannot be replaced"
    ):
        await Author.replace_many([first, second], link_rule=WriteRules.WRITE)
    assert await stored_publishers() == ["p1", "p2"]


EXPECTED_HOOKS = sorted(
    [
        ("owner-before-replace", "b1"),
        ("owner-after-replace", "b1"),
        ("owner-before-replace", "b2"),
        ("owner-after-replace", "b2"),
        ("part-before-replace", "m1"),
        ("part-after-replace", "m1"),
        ("part-before-replace", "m2"),
        ("part-after-replace", "m2"),
    ]
)
BEFORE_HOOKS = sorted(e for e in EXPECTED_HOOKS if "before" in e[0])


async def two_stored_hooked_owners():
    ids = []
    for number in (1, 2):
        owner = HookedOwner(
            name=f"o{number}", part=HookedPart(note=f"n{number}")
        )
        await owner.insert(link_rule=WriteRules.WRITE)
        ids.append(owner.id)
    SEEN.clear()
    return [await HookedOwner.get(one, fetch_links=True) for one in ids]


async def test_replace_many_with_write_runs_the_replace_hooks_once_each(
    hooked_database,
):
    first, second = await two_stored_hooked_owners()
    first.name, second.name = "b1", "b2"
    first.part.note, second.part.note = "m1", "m2"

    await HookedOwner.replace_many([first, second], link_rule=WriteRules.WRITE)

    assert sorted(SEEN) == EXPECTED_HOOKS


async def test_replace_many_with_write_and_a_writer_runs_the_hooks_once_each(
    hooked_database,
):
    first, second = await two_stored_hooked_owners()
    first.name, second.name = "b1", "b2"
    first.part.note, second.part.note = "m1", "m2"
    writer = BulkWriter()

    await HookedOwner.replace_many(
        [first, second], link_rule=WriteRules.WRITE, bulk_writer=writer
    )
    before_commit = list(SEEN)
    await writer.commit()

    assert sorted(SEEN) == EXPECTED_HOOKS
    assert sorted(before_commit) == BEFORE_HOOKS


# a linked class with use_revision ---------------------------------------------


async def stored_whole():
    whole = RevWhole(name="w", part=RevPart(note="n"))
    await whole.insert(link_rule=WriteRules.WRITE)
    return await RevWhole.get(whole.id, fetch_links=True)


async def moved_in_the_database(part):
    """Another writer changes the part: its revision moves on."""
    other = await RevPart.get(part.id)
    other.note = "other"
    await other.save()


async def test_a_linked_class_with_a_revision_is_replaced_when_current(
    revision_database,
):
    stored = await stored_whole()
    stored.part.note = "mine"
    writer = BulkWriter()
    await stored.replace(link_rule=WriteRules.WRITE, bulk_writer=writer)
    assert (await RevPart.get(stored.part.id)).note == "n"
    await writer.commit()
    assert (await RevPart.get(stored.part.id)).note == "mine"


async def test_without_a_writer_a_changed_revision_of_the_linked_is_refused(
    revision_database,
):
    stored = await stored_whole()
    await moved_in_the_database(stored.part)
    stored.part.note = "mine"
    with pytest.raises(RevisionConflictError):
        await stored.replace(link_rule=WriteRules.WRITE)
    assert (await RevPart.get(stored.part.id)).note == "other"


async def test_with_a_writer_a_changed_revision_of_the_linked_is_an_error(
    revision_database,
):
    """The queue holds the replace of the part with the revision it read. At
    commit the server matches no row for it: `commit()` raises
    `RevisionConflictError`. What the server applied stays applied: the owner
    is written, the part is not."""
    stored = await stored_whole()
    await moved_in_the_database(stored.part)
    stored.name = "changed"
    stored.part.note = "mine"
    old_revision = stored.part.beanie_state.revision_id
    writer = BulkWriter()
    await stored.replace(link_rule=WriteRules.WRITE, bulk_writer=writer)
    with pytest.raises(RevisionConflictError):
        await writer.commit()
    assert (await RevWhole.get(stored.id)).name == "changed"
    assert (await RevPart.get(stored.part.id)).note == "other"
    # a write that did not apply leaves the object as it was
    assert stored.part.beanie_state.revision_id == old_revision


async def test_the_owner_with_a_revision_and_a_writer_is_an_error_too(
    revision_database,
):
    part = await RevPart(note="n").insert()
    await moved_in_the_database(part)
    part.note = "mine"
    old_revision = part.beanie_state.revision_id
    writer = BulkWriter()
    await part.replace(bulk_writer=writer)
    with pytest.raises(RevisionConflictError):
        await writer.commit()
    assert (await RevPart.get(part.id)).note == "other"
    assert part.beanie_state.revision_id == old_revision


async def test_replace_many_refuses_a_changed_revision_and_writes_nothing(
    revision_database,
):
    part = await RevPart(note="n").insert()
    fresh = await RevPart(note="x").insert()
    await moved_in_the_database(part)
    part.note = "mine"
    fresh.note = "mine too"
    with pytest.raises(RevisionConflictError):
        await RevPart.replace_many([fresh, part])
    assert (await RevPart.get(fresh.id)).note == "x"
    assert (await RevPart.get(part.id)).note == "other"


async def test_replace_many_with_ignore_revision_writes_over_it(
    revision_database,
):
    part = await RevPart(note="n").insert()
    await moved_in_the_database(part)
    part.note = "mine"
    await RevPart.replace_many([part], ignore_revision=True)
    assert (await RevPart.get(part.id)).note == "mine"

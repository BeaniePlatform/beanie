"""Cascade matrix cells with `BulkWriter`: `replace_many` with
`link_rule=WriteRules.WRITE`, linked classes with `use_revision`, replace hook
timing, and deduplicating a shared linked document across owners on one
writer."""

from collections.abc import Iterator
from typing import Annotated

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Insert, Replace, after_event, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import ReplaceError, RevisionConflictError
from beanie.fields import BackLink, Indexed, Link, WriteRules
from tests.support.bulk_writer import configure_send_way
from tests.support.database import init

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
    def note_before_insert(self) -> None:
        SEEN.append(("book-before-insert", self.id))

    @after_event(Insert)
    def note_after_insert(self) -> None:
        SEEN.append(("book-after-insert", self.id))


class Tag(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True


class Post(Document):
    title: str = ""
    tags: list[Link[Tag]] = Field(default_factory=list)

    class Settings:
        use_soft_delete = True


class RevisionedComponent(Document):
    note: str = ""

    class Settings:
        use_revision = True


class RevisionedAssembly(Document):
    name: str = ""
    component: Link[RevisionedComponent] | None = None


class TrackedComponent(Document):
    note: str = ""

    @before_event(Replace)
    def note_before_replace(self) -> None:
        SEEN.append(("component-before-replace", self.note))

    @after_event(Replace)
    def note_after_replace(self) -> None:
        SEEN.append(("component-after-replace", self.note))


class TrackedOwner(Document):
    name: str = ""
    component: Link[TrackedComponent] | None = None

    @before_event(Replace)
    def note_before_replace(self) -> None:
        SEEN.append(("owner-before-replace", self.name))

    @after_event(Replace)
    def note_after_replace(self) -> None:
        SEEN.append(("owner-after-replace", self.name))


EXPECTED_HOOKS = sorted(
    [
        ("owner-before-replace", "b1"),
        ("owner-after-replace", "b1"),
        ("owner-before-replace", "b2"),
        ("owner-after-replace", "b2"),
        ("component-before-replace", "m1"),
        ("component-after-replace", "m1"),
        ("component-before-replace", "m2"),
        ("component-after-replace", "m2"),
    ]
)
BEFORE_HOOKS = sorted(
    entry for entry in EXPECTED_HOOKS if "before" in entry[0]
)


@pytest.fixture(autouse=True)
def clear_seen() -> Iterator[None]:
    SEEN.clear()
    yield
    SEEN.clear()


async def _two_stored_authors() -> list[Author]:
    ids = []
    for number in (1, 2):
        author = Author(
            name=f"a{number}", publisher=Publisher(name=f"p{number}")
        )
        await author.insert(link_rule=WriteRules.WRITE)
        ids.append(author.id)
    loaded: list[Author] = []
    for author_id in ids:
        fetched = await Author.get(author_id, fetch_links=True)
        assert fetched is not None
        loaded.append(fetched)
    return loaded


async def _stored_publishers() -> list[str]:
    rows = await Publisher.find().sort("name").to_list()
    return [row.name for row in rows]


async def _two_stored_tracked_owners() -> list[TrackedOwner]:
    ids = []
    for number in (1, 2):
        owner = TrackedOwner(
            name=f"o{number}", component=TrackedComponent(note=f"n{number}")
        )
        await owner.insert(link_rule=WriteRules.WRITE)
        ids.append(owner.id)
    SEEN.clear()
    loaded: list[TrackedOwner] = []
    for owner_id in ids:
        fetched = await TrackedOwner.get(owner_id, fetch_links=True)
        assert fetched is not None
        loaded.append(fetched)
    return loaded


async def _stored_assembly() -> RevisionedAssembly:
    assembly = RevisionedAssembly(
        name="w", component=RevisionedComponent(note="n")
    )
    await assembly.insert(link_rule=WriteRules.WRITE)
    loaded = await RevisionedAssembly.get(assembly.id, fetch_links=True)
    assert loaded is not None
    return loaded


def _assert_revision_conflict(
    error: RevisionConflictError, component: RevisionedComponent
) -> None:
    message = str(error)
    assert "revision" in message
    assert "RevisionedComponent" in message
    assert str(component.id) in message
    assert error.beanie_hint is not None
    assert "ignore_revision=True" in error.beanie_hint


async def _move_in_database(component: RevisionedComponent) -> None:
    other = await RevisionedComponent.get(component.id)
    assert other is not None
    other.note = "other"
    await other.save()


def _two_posts() -> tuple[Post, Post]:
    tag = Tag(label="shared")
    return Post(title="p1", tags=[tag]), Post(title="p2", tags=[tag])


async def _tag_rows() -> int:
    return await Tag.get_pymongo_collection().count_documents({})


# replace_many with link_rule=WRITE ------------------------------------------


async def test_replace_many_with_write_writes_the_linked_documents() -> None:
    async with init(Publisher, Author, Book):
        first, second = await _two_stored_authors()
        assert isinstance(first.publisher, Publisher)
        assert isinstance(second.publisher, Publisher)
        first.name, second.name = "b1", "b2"
        first.publisher.name, second.publisher.name = "q1", "q2"
        await Author.replace_many([first, second], link_rule=WriteRules.WRITE)
        assert await _stored_publishers() == ["q1", "q2"]
        rows = await Author.find().sort("name").to_list()
        assert [row.name for row in rows] == ["b1", "b2"]


async def test_replace_many_without_the_rule_leaves_the_linked_alone() -> None:
    async with init(Publisher, Author, Book):
        first, second = await _two_stored_authors()
        assert isinstance(first.publisher, Publisher)
        first.name = "b1"
        first.publisher.name = "q1"
        await Author.replace_many([first, second])
        assert await _stored_publishers() == ["p1", "p2"]
        reloaded = await Author.get(first.id)
        assert reloaded is not None
        assert reloaded.name == "b1"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_replace_many_with_write_and_a_writer_waits_for_commit(
    way: str,
) -> None:
    async with init(Publisher, Author, Book) as env:
        await configure_send_way(env.client, way, Publisher, Author, Book)
        first, second = await _two_stored_authors()
        assert isinstance(first.publisher, Publisher)
        assert isinstance(second.publisher, Publisher)
        first.name = "b1"
        first.publisher.name = "q1"
        second.publisher.name = "q2"
        writer = BulkWriter()
        await Author.replace_many(
            [first, second], link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        assert await _stored_publishers() == ["p1", "p2"]
        before = await Author.get(first.id)
        assert before is not None
        assert before.name == "a1"
        assert len(writer.operations) == 4
        await writer.commit()
        assert await _stored_publishers() == ["q1", "q2"]
        after = await Author.get(first.id)
        assert after is not None
        assert after.name == "b1"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_replace_many_with_write_inserts_a_new_linked_document_once(
    way: str,
) -> None:
    async with init(Publisher, Author, Book) as env:
        await configure_send_way(env.client, way, Publisher, Author, Book)
        first, second = await _two_stored_authors()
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


async def test_replace_many_with_write_checks_everything_before_writing() -> (
    None
):
    async with init(Publisher, Author, Book):
        first, second = await _two_stored_authors()
        assert isinstance(first.publisher, Publisher)
        first.publisher.name = "q1"
        second.id = None
        with pytest.raises(
            ReplaceError, match="A Author without an id cannot be replaced"
        ) as caught:
            await Author.replace_many(
                [first, second], link_rule=WriteRules.WRITE
            )
        assert caught.value.beanie_hint is not None
        assert "Insert the document first" in caught.value.beanie_hint
        assert await _stored_publishers() == ["p1", "p2"]


async def test_replace_many_with_write_runs_the_replace_hooks_once_each() -> (
    None
):
    async with init(TrackedComponent, TrackedOwner):
        first, second = await _two_stored_tracked_owners()
        assert isinstance(first.component, TrackedComponent)
        assert isinstance(second.component, TrackedComponent)
        first.name, second.name = "b1", "b2"
        first.component.note, second.component.note = "m1", "m2"

        await TrackedOwner.replace_many(
            [first, second], link_rule=WriteRules.WRITE
        )

        assert sorted(SEEN) == EXPECTED_HOOKS


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_replace_many_with_write_and_a_writer_runs_the_hooks_once_each(
    way: str,
) -> None:
    async with init(TrackedComponent, TrackedOwner) as env:
        await configure_send_way(
            env.client, way, TrackedComponent, TrackedOwner
        )
        first, second = await _two_stored_tracked_owners()
        assert isinstance(first.component, TrackedComponent)
        assert isinstance(second.component, TrackedComponent)
        first.name, second.name = "b1", "b2"
        first.component.note, second.component.note = "m1", "m2"
        writer = BulkWriter()

        await TrackedOwner.replace_many(
            [first, second], link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        before_commit = list(SEEN)
        await writer.commit()

        assert sorted(SEEN) == EXPECTED_HOOKS
        assert sorted(before_commit) == BEFORE_HOOKS


# linked class with use_revision ---------------------------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_linked_class_with_a_revision_is_replaced_when_current(
    way: str,
) -> None:
    async with init(RevisionedComponent, RevisionedAssembly) as env:
        await configure_send_way(
            env.client, way, RevisionedComponent, RevisionedAssembly
        )
        stored = await _stored_assembly()
        assert isinstance(stored.component, RevisionedComponent)
        stored.component.note = "mine"
        writer = BulkWriter()
        await stored.replace(link_rule=WriteRules.WRITE, bulk_writer=writer)
        before = await RevisionedComponent.get(stored.component.id)
        assert before is not None
        assert before.note == "n"
        await writer.commit()
        after = await RevisionedComponent.get(stored.component.id)
        assert after is not None
        assert after.note == "mine"


async def test_without_a_writer_a_changed_revision_of_the_linked_is_refused() -> (
    None
):
    async with init(RevisionedComponent, RevisionedAssembly):
        stored = await _stored_assembly()
        assert isinstance(stored.component, RevisionedComponent)
        await _move_in_database(stored.component)
        stored.component.note = "mine"
        with pytest.raises(RevisionConflictError) as caught:
            await stored.replace(link_rule=WriteRules.WRITE)
        _assert_revision_conflict(caught.value, stored.component)
        reloaded = await RevisionedComponent.get(stored.component.id)
        assert reloaded is not None
        assert reloaded.note == "other"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_with_a_writer_a_changed_revision_of_the_linked_is_an_error(
    way: str,
) -> None:
    async with init(RevisionedComponent, RevisionedAssembly) as env:
        await configure_send_way(
            env.client, way, RevisionedComponent, RevisionedAssembly
        )
        stored = await _stored_assembly()
        assert isinstance(stored.component, RevisionedComponent)
        await _move_in_database(stored.component)
        stored.name = "changed"
        stored.component.note = "mine"
        old_revision = stored.component.beanie_state.revision_id
        writer = BulkWriter()
        await stored.replace(link_rule=WriteRules.WRITE, bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, stored.component)
        reloaded_owner = await RevisionedAssembly.get(stored.id)
        assert reloaded_owner is not None
        assert reloaded_owner.name == "changed"
        reloaded_component = await RevisionedComponent.get(stored.component.id)
        assert reloaded_component is not None
        assert reloaded_component.note == "other"
        assert stored.component.beanie_state.revision_id == old_revision


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_owner_with_a_revision_and_a_writer_is_an_error_too(
    way: str,
) -> None:
    async with init(RevisionedComponent) as env:
        await configure_send_way(env.client, way, RevisionedComponent)
        component = await RevisionedComponent(note="n").insert()
        await _move_in_database(component)
        component.note = "mine"
        old_revision = component.beanie_state.revision_id
        writer = BulkWriter()
        await component.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, component)
        reloaded = await RevisionedComponent.get(component.id)
        assert reloaded is not None
        assert reloaded.note == "other"
        assert component.beanie_state.revision_id == old_revision


async def test_replace_many_refuses_a_changed_revision_and_writes_nothing() -> (
    None
):
    async with init(RevisionedComponent):
        component = await RevisionedComponent(note="n").insert()
        fresh = await RevisionedComponent(note="x").insert()
        await _move_in_database(component)
        component.note = "mine"
        fresh.note = "mine too"
        with pytest.raises(RevisionConflictError) as caught:
            await RevisionedComponent.replace_many([fresh, component])
        _assert_revision_conflict(caught.value, component)
        reloaded_fresh = await RevisionedComponent.get(fresh.id)
        reloaded_component = await RevisionedComponent.get(component.id)
        assert reloaded_fresh is not None
        assert reloaded_component is not None
        assert reloaded_fresh.note == "x"
        assert reloaded_component.note == "other"


async def test_replace_many_with_ignore_revision_writes_over_it() -> None:
    async with init(RevisionedComponent):
        component = await RevisionedComponent(note="n").insert()
        await _move_in_database(component)
        component.note = "mine"
        await RevisionedComponent.replace_many(
            [component], ignore_revision=True
        )
        reloaded = await RevisionedComponent.get(component.id)
        assert reloaded is not None
        assert reloaded.note == "mine"


# shared linked document queued once on one writer ---------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_insert_many_queues_a_shared_link_once(way: str) -> None:
    async with init(Tag, Post) as env:
        await configure_send_way(env.client, way, Tag, Post)
        one, two = _two_posts()
        async with BulkWriter() as writer:
            await Post.insert_many(
                [one, two], link_rule=WriteRules.WRITE, bulk_writer=writer
            )
            assert len(writer.operations) == 3
        assert await _tag_rows() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_insert_one_queue_a_shared_link_once(way: str) -> None:
    async with init(Tag, Post) as env:
        await configure_send_way(env.client, way, Tag, Post)
        one, two = _two_posts()
        async with BulkWriter() as writer:
            await Post.insert_one(
                one, bulk_writer=writer, link_rule=WriteRules.WRITE
            )
            await Post.insert_one(
                two, bulk_writer=writer, link_rule=WriteRules.WRITE
            )
            assert len(writer.operations) == 3
        assert await _tag_rows() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_saves_queue_a_shared_link_once(way: str) -> None:
    async with init(Tag, Post) as env:
        await configure_send_way(env.client, way, Tag, Post)
        one, two = _two_posts()
        async with BulkWriter() as writer:
            await one.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
            await two.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
            assert len(writer.operations) == 3
        assert await _tag_rows() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_replaces_queue_a_shared_link_once(way: str) -> None:
    async with init(Tag, Post) as env:
        await configure_send_way(env.client, way, Tag, Post)
        one, two = _two_posts()
        await one.insert(link_rule=WriteRules.WRITE)
        await two.insert()
        async with BulkWriter() as writer:
            await one.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)
            await two.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)
            assert len(writer.operations) == 3
        assert await _tag_rows() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_shared_link_on_another_writer_is_queued_there(
    way: str,
) -> None:
    async with init(Tag, Post) as env:
        await configure_send_way(env.client, way, Tag, Post)
        one, two = _two_posts()
        first, second = BulkWriter(), BulkWriter()
        await Post.insert_one(
            one, bulk_writer=first, link_rule=WriteRules.WRITE
        )
        await Post.insert_one(
            two, bulk_writer=second, link_rule=WriteRules.WRITE
        )
        assert len(first.operations) == 2
        assert len(second.operations) == 2


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_after_commit_the_shared_link_can_be_queued_again(
    way: str,
) -> None:
    async with init(Tag, Post) as env:
        await configure_send_way(env.client, way, Tag, Post)
        one, two = _two_posts()
        writer = BulkWriter()
        await Post.insert_one(
            one, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        await writer.commit()
        await two.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        assert len(writer.operations) == 2

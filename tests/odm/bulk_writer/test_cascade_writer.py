"""Write and delete cascades queued on a `BulkWriter`: forward Link / owner /
BackLink ordering, hooks, cycles, soft/hard delete cascades, session/skip
validation, partial failure, transactions, and mixed actions on the same linked
document in one writer."""

from collections.abc import Iterator
from typing import Annotated, Any, cast

import pytest
from bson import ObjectId
from pydantic import Field
from pymongo import InsertOne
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
from beanie.exceptions import NotSupportedError, QueryError
from beanie.fields import BackLink, DeleteRules, Indexed, Link, WriteRules
from tests.support.bulk_writer import configure_send_way
from tests.support.database import init, require_replica_set

pytestmark = pytest.mark.feature

SEEN: list[tuple[str, object]] = []
REFUSED_SESSION = r"BulkWriter\(session="
EMPTY_COUNTS = {"Publisher": 0, "Author": 0, "Book": 0, "Post": 0, "Tag": 0}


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

    @before_event(Delete)
    def refuse_the_bad_one(self) -> None:
        if self.title == "bad":
            raise ValueError("a book with this title cannot be deleted")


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


CASCADE_MODELS = (Publisher, Author, Book, Post, Tag)


@pytest.fixture(autouse=True)
def clear_seen() -> Iterator[None]:
    SEEN.clear()
    yield
    SEEN.clear()


def _new_author(
    name: str = "a",
    books: tuple[str, ...] = ("b1", "b2"),
    publisher: str | None = "p",
) -> Author:
    author = Author(
        name=name,
        publisher=Publisher(name=publisher) if publisher else None,
        books=[Book(title=title) for title in books],
    )
    for book in author.books:
        assert isinstance(book, Book)
        book.author = author
    return author


async def _stored_author() -> Author:
    author = _new_author()
    await author.insert(link_rule=WriteRules.WRITE)
    stored = await Author.get(author.id, fetch_links=True)
    assert stored is not None
    return stored


async def _stored_post() -> Post:
    author = _new_author(books=(), publisher=None)
    post = Post(
        title="p", author=author, tags=[Tag(label="t1"), Tag(label="t2")]
    )
    await post.insert(link_rule=WriteRules.WRITE)
    stored = await Post.get(post.id, fetch_links=True)
    assert stored is not None
    return stored


async def _counts() -> dict[str, int]:
    return {
        model.__name__: await model.get_pymongo_collection().count_documents(
            {}
        )
        for model in CASCADE_MODELS
    }


def _keys(writer: BulkWriter) -> list[Any]:
    return [
        op._doc["_id"] for op in writer.operations if isinstance(op, InsertOne)
    ]


def _targets(writer: BulkWriter) -> list[Any]:
    return [
        op._doc["_id"] if isinstance(op, InsertOne) else op._filter["_id"]
        for op in writer.operations
    ]


# insert_one -----------------------------------------------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_insert_one_with_write_queues_the_whole_cascade(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author()
        assert (
            await Author.insert_one(
                author, bulk_writer=writer, link_rule=WriteRules.WRITE
            )
            is author
        )
        assert await _counts() == EMPTY_COUNTS
        first, second = author.books
        assert isinstance(author.publisher, Publisher)
        assert isinstance(first, Book)
        assert isinstance(second, Book)
        assert _keys(writer) == [
            author.publisher.id,
            author.id,
            first.id,
            second.id,
        ]
        await writer.commit()
        assert await _counts() == {
            **EMPTY_COUNTS,
            "Publisher": 1,
            "Author": 1,
            "Book": 2,
        }
        stored = await Book.get(first.id, fetch_links=True)
        assert stored is not None
        assert isinstance(stored.author, Author)
        assert stored.author.id == author.id
        stored_owner = await Author.get(author.id, fetch_links=True)
        assert stored_owner is not None
        assert isinstance(stored_owner.publisher, Publisher)
        assert stored_owner.publisher.name == "p"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_ids_are_set_when_queued_and_hooks_see_them(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author(books=("b1",))
        await Author.insert_one(
            author, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        book = author.books[0]
        assert isinstance(author.publisher, Publisher)
        assert isinstance(book, Book)
        assert isinstance(author.publisher.id, ObjectId)
        assert isinstance(author.id, ObjectId)
        assert [name for name, _ in SEEN] == ["book-before-insert"]
        await writer.commit()
        assert [name for name, _ in SEEN] == [
            "book-before-insert",
            "book-after-insert",
        ]
        assert [seen_id for _, seen_id in SEEN] == [None, book.id]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_depth_two_goes_in_the_order_of_the_plan(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author(books=())
        book = Book(title="t", author=author)
        await Book.insert_one(
            book, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        assert isinstance(author.publisher, Publisher)
        assert _keys(writer) == [
            author.publisher.id,
            author.id,
            book.id,
        ]
        await writer.commit()
        assert (await _counts())["Book"] == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_same_document_twice_is_queued_once(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        tag = Tag(label="x")
        post = Post(title="p", tags=[tag, tag])
        await Post.insert_one(
            post, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        assert _keys(writer) == [tag.id, post.id]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_unsaved_documents_with_equal_fields_are_two_rows(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        first = Tag(label="same")
        second = Tag(label="same")
        post = Post(title="p", tags=[first, second])
        await Post.insert_one(
            post, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        assert _keys(writer) == [first.id, second.id, post.id]
        assert first.id != second.id
        await writer.commit()
        assert (await _counts())["Tag"] == 2


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_cycle_ends(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author(books=("b1",))
        first_book = author.books[0]
        assert isinstance(first_book, Book)
        first_book.author = author
        await Author.insert_one(
            author, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        assert len(writer.operations) == 3


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_error_in_a_before_action_queues_nothing(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_author()
        writer = BulkWriter()
        first_book = stored.books[0]
        assert isinstance(first_book, Book)
        first_book.title = "bad"
        with pytest.raises(ValueError, match="cannot be deleted"):
            await stored.delete(
                bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
            )
        assert writer.operations == []
        assert (await _counts())["Book"] == 2


# replace --------------------------------------------------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_replace_with_write_queues_the_whole_cascade(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_author()
        assert isinstance(stored.publisher, Publisher)
        first_book = stored.books[0]
        assert isinstance(first_book, Book)
        stored.name = "changed"
        stored.publisher.name = "changed-p"
        first_book.title = "changed-b"
        writer = BulkWriter()
        assert (
            await stored.replace(
                bulk_writer=writer, link_rule=WriteRules.WRITE
            )
            is stored
        )
        before = await Author.get(stored.id, fetch_links=True)
        assert before is not None
        assert isinstance(before.publisher, Publisher)
        assert before.name == "a"
        assert before.publisher.name == "p"
        assert len(writer.operations) == 4
        await writer.commit()
        after = await Author.get(stored.id, fetch_links=True)
        assert after is not None
        assert isinstance(after.publisher, Publisher)
        assert after.name == "changed"
        assert after.publisher.name == "changed-p"
        assert sorted(
            book.title for book in after.books if isinstance(book, Book)
        ) == ["b2", "changed-b"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_replace_with_write_inserts_a_new_linked_document(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_author()
        stored.books.append(Book(title="b3"))
        writer = BulkWriter()
        await stored.replace(bulk_writer=writer, link_rule=WriteRules.WRITE)
        assert (await _counts())["Book"] == 2
        await writer.commit()
        assert (await _counts())["Book"] == 3


# delete ---------------------------------------------------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_plain_delete_waits_for_commit(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_author()
        writer = BulkWriter()
        assert (
            await stored.delete(
                bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
            )
            is None
        )
        assert await _counts() == {
            **EMPTY_COUNTS,
            "Publisher": 1,
            "Author": 1,
            "Book": 2,
        }
        assert len(writer.operations) == 4
        await writer.commit()
        assert await _counts() == EMPTY_COUNTS


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_soft_delete_waits_for_commit(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_post()
        writer = BulkWriter()
        assert (
            await stored.delete(
                bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
            )
            is None
        )
        assert await _counts() == {
            **EMPTY_COUNTS,
            "Author": 1,
            "Post": 1,
            "Tag": 2,
        }
        raw = await Post.get_pymongo_collection().find_one({})
        assert raw is not None
        assert raw["_deleted_at"] is None
        await writer.commit()
        assert (await _counts())["Author"] == 0
        for model in (Tag, Post):
            for row in await model.get_pymongo_collection().find().to_list():
                assert row["_deleted_at"] is not None
        assert (await _counts())["Tag"] == 2


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_hard_delete_waits_for_commit(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_post()
        writer = BulkWriter()
        assert (
            await stored.delete(
                hard=True,
                bulk_writer=writer,
                link_rule=DeleteRules.DELETE_LINKS,
            )
            is None
        )
        assert (await _counts())["Tag"] == 2
        assert (await _counts())["Post"] == 1
        await writer.commit()
        assert await _counts() == EMPTY_COUNTS


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_marked_linked_document_is_left_alone(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_post()
        first_tag = stored.tags[0]
        assert isinstance(first_tag, Tag)
        await first_tag.delete()
        reloaded = await Post.get(
            stored.id, fetch_links=True, with_deleted=True
        )
        assert reloaded is not None
        writer = BulkWriter()
        await reloaded.delete(
            bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
        )
        assert len(writer.operations) == 3


# call rules -----------------------------------------------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_insert_one_refuses_a_session_next_to_a_writer(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author()
        async with env.client.start_session() as session:
            call = Author.insert_one(
                author,
                bulk_writer=writer,
                session=session,
                link_rule=WriteRules.WRITE,
            )
            with pytest.raises(NotSupportedError, match=REFUSED_SESSION):
                await call
        assert writer.operations == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_replace_refuses_a_session_next_to_a_writer(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_author()
        writer = BulkWriter()
        async with env.client.start_session() as session:
            call = stored.replace(
                bulk_writer=writer, session=session, link_rule=WriteRules.WRITE
            )
            with pytest.raises(NotSupportedError, match=REFUSED_SESSION):
                await call
        assert writer.operations == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_delete_refuses_a_session_next_to_a_writer(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_post()
        writer = BulkWriter()
        async with env.client.start_session() as session:
            call = stored.delete(
                bulk_writer=writer,
                session=session,
                link_rule=DeleteRules.DELETE_LINKS,
            )
            with pytest.raises(NotSupportedError, match=REFUSED_SESSION):
                await call
        assert writer.operations == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_hard_delete_refuses_a_session_next_to_a_writer(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_post()
        writer = BulkWriter()
        async with env.client.start_session() as session:
            call = stored.delete(
                hard=True,
                bulk_writer=writer,
                session=session,
                link_rule=DeleteRules.DELETE_LINKS,
            )
            with pytest.raises(NotSupportedError, match=REFUSED_SESSION):
                await call
        assert writer.operations == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_wrong_skip_value_wins_over_the_other_checks(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        async with env.client.start_session() as session:
            with pytest.raises(QueryError) as caught:
                await Author.insert_one(
                    _new_author(),
                    bulk_writer=writer,
                    session=session,
                    link_rule=WriteRules.WRITE,
                    skip_actions_on=cast(Any, "bogus"),
                )
        assert "skip_actions_on" in str(caught.value)
        assert "'bogus'" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "SkipActionsOn.OWNER" in caught.value.beanie_hint
        assert writer.operations == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_skip_actions_on_reaches_the_linked_documents(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        await Author.insert_one(
            _new_author(books=("b1",)),
            bulk_writer=writer,
            link_rule=WriteRules.WRITE,
            skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
        )
        assert SEEN == []
        assert len(writer.operations) == 3


# failure at commit and transaction ------------------------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_failure_in_the_middle_keeps_the_rest_queued(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author(books=("same", "same", "other"))
        await Author.insert_one(
            author, bulk_writer=writer, link_rule=WriteRules.WRITE
        )
        with pytest.raises(OperationFailure):
            await writer.commit()
        counted = await _counts()
        assert counted["Publisher"] == 1
        assert counted["Author"] == 1
        assert counted["Book"] == 1
        assert len(writer.operations) == 2


@pytest.mark.replica_set
@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_cascade_in_a_transaction_is_all_or_nothing(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await require_replica_set(env.client)
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        async with env.client.start_session() as session:
            writer = BulkWriter(session=session)
            await Author.insert_one(
                _new_author(books=("same", "same")),
                bulk_writer=writer,
                link_rule=WriteRules.WRITE,
            )
            with pytest.raises(OperationFailure):
                async with await session.start_transaction():
                    await writer.commit()
        assert await _counts() == EMPTY_COUNTS


# save -----------------------------------------------------------------------


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_save_with_write_on_a_new_owner_queues_the_whole_cascade(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author()
        assert (
            await author.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
            is author
        )
        assert await _counts() == EMPTY_COUNTS
        first, second = author.books
        assert isinstance(author.publisher, Publisher)
        assert isinstance(first, Book)
        assert isinstance(second, Book)
        assert _targets(writer) == [
            author.publisher.id,
            author.id,
            first.id,
            second.id,
        ]
        await writer.commit()
        assert await _counts() == {
            **EMPTY_COUNTS,
            "Publisher": 1,
            "Author": 1,
            "Book": 2,
        }
        stored = await Book.get(first.id, fetch_links=True)
        assert stored is not None
        assert isinstance(stored.author, Author)
        assert stored.author.id == author.id


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_save_with_write_on_an_existing_owner(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        stored = await _stored_author()
        assert isinstance(stored.publisher, Publisher)
        first_book = stored.books[0]
        assert isinstance(first_book, Book)
        stored.name = "changed"
        stored.publisher.name = "changed-p"
        first_book.title = "changed-b"
        stored.books.append(Book(title="b3", author=stored))
        writer = BulkWriter()
        await stored.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        before = await Author.get(stored.id, fetch_links=True)
        assert before is not None
        assert isinstance(before.publisher, Publisher)
        assert before.name == "a"
        assert before.publisher.name == "p"
        assert (await _counts())["Book"] == 2
        assert len(writer.operations) == 5
        await writer.commit()
        after = await Author.get(stored.id, fetch_links=True)
        assert after is not None
        assert isinstance(after.publisher, Publisher)
        assert after.name == "changed"
        assert after.publisher.name == "changed-p"
        assert sorted(
            book.title for book in after.books if isinstance(book, Book)
        ) == ["b2", "b3", "changed-b"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_save_with_a_writer_and_no_rule_queues_only_the_owner(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        author = _new_author(publisher=None, books=())
        await author.save(bulk_writer=writer)
        assert _targets(writer) == [author.id]
        assert isinstance(author.id, ObjectId)
        await writer.commit()
        assert await _counts() == {**EMPTY_COUNTS, "Author": 1}


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_save_refuses_a_session_next_to_a_writer(way: str) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        async with env.client.start_session() as session:
            call = _new_author().save(
                bulk_writer=writer,
                session=session,
                link_rule=WriteRules.WRITE,
            )
            with pytest.raises(NotSupportedError, match=REFUSED_SESSION):
                await call
        assert writer.operations == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_save_checks_a_wrong_skip_value_before_the_session(
    way: str,
) -> None:
    async with init(*CASCADE_MODELS) as env:
        await configure_send_way(env.client, way, *CASCADE_MODELS)
        writer = BulkWriter()
        async with env.client.start_session() as session:
            call = _new_author().save(
                bulk_writer=writer,
                session=session,
                link_rule=WriteRules.WRITE,
                skip_actions_on=cast(Any, "bogus"),
            )
            with pytest.raises(QueryError) as caught:
                await call
        assert "skip_actions_on" in str(caught.value)
        assert "'bogus'" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "SkipActionsOn.OWNER" in caught.value.beanie_hint
        assert writer.operations == []


# different actions on the same linked document in one writer ----------------


async def test_a_save_and_then_a_delete_of_the_same_linked_document() -> None:
    async with init(Publisher, Author, Book):
        author = Author(name="a", publisher=Publisher(name="p"))
        await author.insert(link_rule=WriteRules.WRITE)
        loaded = await Author.get(author.id, fetch_links=True)
        assert loaded is not None
        assert isinstance(loaded.publisher, Publisher)
        loaded.publisher.name = "renamed"
        async with BulkWriter() as writer:
            await loaded.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
            await loaded.delete(
                bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
            )
        assert await Publisher.count() == 0
        assert await Author.count() == 0


async def test_the_same_action_twice_is_still_queued_once() -> None:
    async with init(Publisher, Author, Book):
        author = Author(name="a", publisher=Publisher(name="p"))
        await author.insert(link_rule=WriteRules.WRITE)
        loaded = await Author.get(author.id, fetch_links=True)
        assert loaded is not None
        assert isinstance(loaded.publisher, Publisher)
        loaded.publisher.name = "renamed"
        writer = BulkWriter()
        await loaded.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        queued = len(writer.operations)
        await loaded.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        assert len(writer.operations) == queued + 1
        await writer.commit()
        found = await Publisher.find_one()
        assert found is not None
        assert found.name == "renamed"


async def test_a_delete_and_then_a_save_ends_in_call_order() -> None:
    async with init(Publisher, Author, Book):
        author = Author(name="a", publisher=Publisher(name="p"))
        await author.insert(link_rule=WriteRules.WRITE)
        loaded = await Author.get(author.id, fetch_links=True)
        assert loaded is not None
        assert isinstance(loaded.publisher, Publisher)
        async with BulkWriter() as writer:
            await loaded.delete(
                bulk_writer=writer, link_rule=DeleteRules.DELETE_LINKS
            )
            loaded.publisher.name = "back"
            await loaded.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
        assert [p.name for p in await Publisher.find().to_list()] == ["back"]

"""A `session` next to a `bulk_writer` is refused by every write that takes a
writer, before anything is queued: the session goes to the writer,
`BulkWriter(session=session)`. A wrong `skip_actions_on` is reported before
the session."""

from typing import Annotated

import pytest
from pydantic import Field

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import NotSupportedError, QueryError
from beanie.fields import BackLink, DeleteRules, Indexed, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

MESSAGE = (
    "a session cannot be given together with bulk_writer: give it to the "
    "writer instead, BulkWriter(session=session)"
)
HINT = "Give the session to the writer: BulkWriter(session=session)."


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


class SoftTag(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True


class SoftPost(Document):
    title: str = ""
    author: Link[Author] | None = None
    tags: list[Link[SoftTag]] = Field(default_factory=list)

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Publisher, Author, Book, SoftTag, SoftPost) as database:
        yield database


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
    author = new_author()
    await author.insert(link_rule=WriteRules.WRITE)
    return await Author.get(author.id, fetch_links=True)


async def stored_post():
    author = new_author(books=(), publisher=None)
    post = SoftPost(
        title="p",
        author=author,
        tags=[SoftTag(label="t1"), SoftTag(label="t2")],
    )
    await post.insert(link_rule=WriteRules.WRITE)
    return await SoftPost.get(post.id, fetch_links=True)


def assert_refused(error: NotSupportedError) -> None:
    assert str(error) == MESSAGE
    assert error.beanie_hint == HINT


async def test_insert_one_refuses_a_session_next_to_a_writer(database):
    writer = BulkWriter()
    async with database.client.start_session() as session:
        call = Author.insert_one(
            new_author(),
            bulk_writer=writer,
            session=session,
            link_rule=WriteRules.WRITE,
        )
        with pytest.raises(NotSupportedError) as caught:
            await call
    assert_refused(caught.value)
    assert len(writer.operations) == 0


async def test_replace_refuses_a_session_next_to_a_writer(database):
    stored = await stored_author()
    writer = BulkWriter()
    async with database.client.start_session() as session:
        call = stored.replace(
            bulk_writer=writer, session=session, link_rule=WriteRules.WRITE
        )
        with pytest.raises(NotSupportedError) as caught:
            await call
    assert_refused(caught.value)
    assert len(writer.operations) == 0


async def test_save_refuses_a_session_next_to_a_writer(database):
    writer = BulkWriter()
    async with database.client.start_session() as session:
        call = new_author().save(
            bulk_writer=writer, session=session, link_rule=WriteRules.WRITE
        )
        with pytest.raises(NotSupportedError) as caught:
            await call
    assert_refused(caught.value)
    assert len(writer.operations) == 0


async def test_delete_refuses_a_session_next_to_a_writer(database):
    stored = await stored_post()
    writer = BulkWriter()
    async with database.client.start_session() as session:
        call = stored.delete(
            bulk_writer=writer,
            session=session,
            link_rule=DeleteRules.DELETE_LINKS,
        )
        with pytest.raises(NotSupportedError) as caught:
            await call
    assert_refused(caught.value)
    assert len(writer.operations) == 0


async def test_hard_delete_refuses_a_session_next_to_a_writer(database):
    stored = await stored_post()
    writer = BulkWriter()
    async with database.client.start_session() as session:
        call = stored.delete(
            hard=True,
            bulk_writer=writer,
            session=session,
            link_rule=DeleteRules.DELETE_LINKS,
        )
        with pytest.raises(NotSupportedError) as caught:
            await call
    assert_refused(caught.value)
    assert len(writer.operations) == 0


async def test_insert_one_reports_a_wrong_skip_value_before_the_session(
    database,
):
    writer = BulkWriter()
    async with database.client.start_session() as session:
        with pytest.raises(QueryError):
            await Author.insert_one(
                new_author(),
                bulk_writer=writer,
                session=session,
                link_rule=WriteRules.WRITE,
                skip_actions_on="bogus",
            )
    assert len(writer.operations) == 0


async def test_save_reports_a_wrong_skip_value_before_the_session(database):
    writer = BulkWriter()
    async with database.client.start_session() as session:
        call = new_author().save(
            bulk_writer=writer,
            session=session,
            link_rule=WriteRules.WRITE,
            skip_actions_on="bogus",
        )
        with pytest.raises(QueryError):
            await call
    assert len(writer.operations) == 0

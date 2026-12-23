"""A write query that is built and never awaited gives a RuntimeWarning once,
when the object is freed, like a coroutine that was never awaited. A query kept
in a variable and awaited later is not touched; the steps of a chain are not
warned about, only the query the chain ended with. A read query that is dropped
changes nothing and does not warn (docs/odm/find.md, "A call builds the query,
await runs it")."""

import gc
import warnings

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError, UpdateError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Note(Document):
    title: str = ""


@pytest.fixture
async def database():
    async with init(Note) as database:
        await Note.insert_many([Note(title="a"), Note(title="b")])
        yield database


def _freed() -> None:
    gc.collect()


@pytest.mark.parametrize(
    "build, name",
    [
        (lambda: Note.find(Note.title == "a").delete(), "DeleteMany"),
        (lambda: Note.find_one(Note.title == "a").delete(), "DeleteOne"),
        (
            lambda: Note.find(Note.title == "a").update(
                {"$set": {"title": "x"}}
            ),
            "UpdateMany",
        ),
        (
            lambda: Note.find_one(Note.title == "a").update(
                {"$set": {"title": "x"}}
            ),
            "UpdateOne",
        ),
        (
            lambda: Note.find_one(Note.title == "a").replace_one(
                Note(title="x")
            ),
            "ReplaceOne",
        ),
        (lambda: Note.delete_all(), "DeleteMany"),
        (lambda: Note.update_all({"$set": {"title": "x"}}), "UpdateMany"),
    ],
)
async def test_a_write_query_that_is_dropped_warns_once(build, name, database):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        build()
        _freed()
    texts = [str(w.message) for w in caught if w.category is RuntimeWarning]
    assert texts == [f"{name} was created and never awaited (use await)"]
    assert await Note.count() == 2


async def test_an_awaited_query_does_not_warn(database):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        await Note.find(Note.title == "a").delete()
        _freed()
    assert await Note.count() == 1


async def test_a_query_kept_in_a_variable_and_awaited_later_does_not_warn(
    database,
):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        query = Note.find(Note.title == "a").delete()
        _freed()
        await query
        await query
        del query
        _freed()


async def test_the_steps_of_a_chain_are_not_warned_about(database):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        await (
            Note.find(Note.title == "a")
            .update({"$set": {"title": "x"}})
            .update({"$set": {"title": "y"}})
        )
        _freed()
    assert await Note.find(Note.title == "y").count() == 1


async def test_a_query_that_is_queued_on_a_bulk_writer_does_not_warn(database):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        async with BulkWriter() as writer:
            await Note.find(Note.title == "a").delete(bulk_writer=writer)
        _freed()
    assert await Note.count() == 1


async def test_an_awaited_replace_one_does_not_warn(database):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        await Note.find_one(Note.title == "a").replace_one(Note(title="x"))
        _freed()
    assert await Note.find(Note.title == "x").count() == 1


def test_a_chain_call_that_refuses_does_not_warn_about_the_query_it_dropped(
    database,
):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(UpdateError):
            Note.find(Note.title == "a").update(
                {"$set": {"title": "x"}}, return_document=1
            ).update({"$set": {"title": "y"}}, bulk_writer=BulkWriter())
        with pytest.raises(UpdateError):
            Note.find_one(Note.title == "a").update(
                {"$set": {"title": "x"}}, return_document=1
            ).update({"$set": {"title": "y"}}, bulk_writer=BulkWriter())
        _freed()


async def test_a_refusing_update_with_a_session_does_not_warn_about_its_copy(
    database,
):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        async with database.client.start_session() as session:
            with pytest.raises(UpdateError):
                Note.find(Note.title == "a").update(
                    {"$set": {"title": "x"}}
                ).update(
                    {"$set": {"title": "y"}},
                    session=session,
                    bulk_writer=BulkWriter(),
                    return_document=1,
                )
            with pytest.raises(UpdateError):
                Note.find_one(Note.title == "a").update(
                    {"$set": {"title": "x"}}
                ).update(
                    {"$set": {"title": "y"}},
                    session=session,
                    bulk_writer=BulkWriter(),
                    projection={"title": 1},
                )
        _freed()


def test_a_refusing_upsert_does_not_warn_about_the_query_it_dropped(database):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(UpdateError):
            Note.find(Note.title == "a").update(
                {"$set": {"title": "x"}}
            ).upsert({"$set": {"title": "y"}}, on_insert="not a document")
        with pytest.raises(UpdateError):
            Note.find_one(Note.title == "a").update(
                {"$set": {"title": "x"}}
            ).upsert({"$set": {"title": "y"}}, on_insert="not a document")
        _freed()


def test_a_selection_refused_for_a_bulk_writer_does_not_warn(database):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(QueryError):
            Note.find(Note.title == "a").limit(1).update(
                {"$set": {"title": "x"}}, bulk_writer=BulkWriter()
            )
        with pytest.raises(QueryError):
            Note.find(Note.title == "a").limit(1).delete(
                bulk_writer=BulkWriter()
            )
        _freed()


def test_a_dropped_read_query_does_not_warn(database):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Note.find(Note.title == "a")
        Note.find_one(Note.title == "a")
        _freed()

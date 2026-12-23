"""A call on a model or on a query only BUILDS a query object, and nothing
reaches the database until the query is read or awaited (docs/odm/find.md,
"A call builds the query, await runs it"). A real command listener of the
driver sees what goes to the database."""

import inspect
from collections.abc import Callable
from typing import Any

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.queries import (
    DeleteMany,
    DeleteOne,
    FindMany,
    FindOne,
    ReplaceOne,
    UpdateMany,
    UpdateOne,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

SENT = {
    "find",
    "aggregate",
    "update",
    "delete",
    "insert",
    "findAndModify",
    "count",
    "distinct",
}


class Note(Document):
    title: str = ""

    class Settings:
        use_soft_delete = True


class Seen(monitoring.CommandListener):
    """The commands that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.names: list[str] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in SENT:
            self.names.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


seen_commands = Seen()
monitoring.register(seen_commands)

SET = {"$set": {"title": "x"}}

CALLS: dict[str, tuple[Callable[[], Any], type]] = {
    "find": (lambda: Note.find(Note.title == "a"), FindMany),
    "find_one": (lambda: Note.find_one(Note.title == "a"), FindOne),
    "update_all": (lambda: Note.update_all(SET), UpdateMany),
    "delete_all": (lambda: Note.delete_all(), DeleteMany),
    "many.update": (
        lambda: Note.find(Note.title == "a").update(SET),
        UpdateMany,
    ),
    "many.update_many": (
        lambda: Note.find(Note.title == "a").update_many(SET),
        UpdateMany,
    ),
    "many.upsert": (
        lambda: Note.find(Note.title == "zz").upsert(
            SET, on_insert=Note(title="zz")
        ),
        UpdateMany,
    ),
    "many.delete": (lambda: Note.find(Note.title == "a").delete(), DeleteMany),
    "many.delete_many": (
        lambda: Note.find(Note.title == "a").delete_many(),
        DeleteMany,
    ),
    "many.restore": (
        lambda: Note.find(Note.title == "a", with_deleted=True).restore(),
        UpdateMany,
    ),
    "one.update": (
        lambda: Note.find_one(Note.title == "a").update(SET),
        UpdateOne,
    ),
    "one.update_one": (
        lambda: Note.find_one(Note.title == "a").update_one(SET),
        UpdateOne,
    ),
    "one.upsert": (
        lambda: Note.find_one(Note.title == "zz").upsert(
            SET, on_insert=Note(title="zz")
        ),
        UpdateOne,
    ),
    "one.delete": (
        lambda: Note.find_one(Note.title == "a").delete(),
        DeleteOne,
    ),
    "one.delete_one": (
        lambda: Note.find_one(Note.title == "a").delete_one(),
        DeleteOne,
    ),
    "one.restore": (
        lambda: Note.find_one(Note.title == "a", with_deleted=True).restore(),
        UpdateOne,
    ),
}


@pytest.fixture
async def database():
    async with init(Note) as database:
        await Note.insert_many([Note(title="a"), Note(title="a")])
        seen_commands.database = database.name
        seen_commands.names.clear()
        yield database


@pytest.mark.parametrize("name", list(CALLS))
async def test_a_call_builds_a_query_and_sends_nothing_before_the_await(
    database, name
):
    build, expected = CALLS[name]
    query = build()
    assert type(query) is expected, type(query)
    assert seen_commands.names == []
    if isinstance(query, FindMany):
        await query.to_list()
    else:
        await query
    assert seen_commands.names != []


async def test_replace_one_builds_a_query_and_sends_nothing_before_the_await(
    database,
):
    query = Note.find_one(Note.title == "a").replace_one(Note(title="b"))
    assert isinstance(query, ReplaceOne), type(query)
    assert seen_commands.names == []
    await query


def test_the_methods_that_act_on_a_loaded_document_are_awaited_calls():
    for name in ("save", "insert", "replace", "delete", "update"):
        assert inspect.iscoroutinefunction(getattr(Note, name)), name

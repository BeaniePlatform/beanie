"""Feature tests for shared collection classes inside vs outside migrations."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from beanie import Document
from beanie.exceptions import InitError
from beanie.migrations import iterative_migration
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import MigrationLog
from beanie.migrations._runner import MigrationNode
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    scratch_database,
)

pytestmark = pytest.mark.feature


class OldNote(Document):
    label: str

    class Settings:
        name = "shared_notes"


class Note(Document):
    title: str

    class Settings:
        name = "shared_notes"


class PlainNote(Document):
    rank: int = 0

    class Settings:
        name = "shared_notes"


class DraftArticle(Document):
    summary: str = ""

    class Settings:
        name = "shared_articles"


class PublishedArticle(Document):
    body: str = ""

    class Settings:
        name = "shared_articles"


async def _rename_forward(
    input_document: OldNote, output_document: Note
) -> None:
    await asyncio.sleep(0)
    output_document.title = input_document.label.upper()


async def _rename_backward(
    input_document: Note, output_document: OldNote
) -> None:
    await asyncio.sleep(0)
    output_document.label = input_document.title.lower()


class Forward:
    step = iterative_migration()(_rename_forward)


class Backward:
    step = iterative_migration()(_rename_backward)


@pytest.fixture
async def context() -> AsyncIterator[MigrationContext]:
    async with scratch_database("shared_col") as database:
        await init_on(database, MigrationLog)
        yield MigrationContext(client=database.client, database=database)


async def _run(
    context: MigrationContext, cls: type, *, transaction: bool
) -> None:
    await MigrationNode("node", context).run_migration_class(
        cls,
        allow_index_dropping=False,
        use_transaction=transaction,
        log_as=None,
    )


@pytest.mark.replica_set
async def test_a_migration_on_one_collection_runs_forward_and_backward(
    context: MigrationContext,
) -> None:
    await require_replica_set(context.client)
    collection = context.database["shared_notes"]
    await collection.insert_many([{"label": "a"}, {"label": "b"}])

    await _run(context, Forward, transaction=True)
    rows = [row async for row in collection.find({}).sort("_id")]
    assert [row["title"] for row in rows] == ["A", "B"]
    assert all("label" not in row for row in rows)

    await _run(context, Backward, transaction=True)
    rows = [row async for row in collection.find({}).sort("_id")]
    assert [row["label"] for row in rows] == ["a", "b"]
    assert all("title" not in row for row in rows)


async def test_two_migrations_one_after_another_on_the_same_collection(
    context: MigrationContext,
) -> None:
    collection = context.database["shared_notes"]
    await collection.insert_one({"label": "x"})
    await _run(context, Forward, transaction=False)
    await _run(context, Backward, transaction=False)
    await _run(context, Forward, transaction=False)
    row = await collection.find_one({})
    assert row is not None
    assert row["title"] == "X"


async def test_the_users_own_init_with_the_same_classes_is_refused() -> None:
    with pytest.raises(InitError) as caught:
        async with init(DraftArticle, PublishedArticle):
            pass
    message = str(caught.value)
    assert "DraftArticle" in message
    assert "PublishedArticle" in message
    assert "independent classes" in message
    assert "same collection 'shared_articles'" in message
    assert caught.value.beanie_hint == (
        "Add an empty root class with Settings.is_root = True and let each "
        "of the classes inherit it."
    )


async def test_a_migration_class_and_an_independent_class_in_a_user_call(
    context: MigrationContext,
) -> None:
    await context.database["shared_notes"].insert_one({"label": "x"})
    await _run(context, Forward, transaction=False)
    with pytest.raises(InitError) as caught:
        await init_on(context.database, Note, PlainNote)
    message = str(caught.value)
    assert "Note" in message
    assert "PlainNote" in message
    assert "independent classes" in message
    assert "same collection 'shared_notes'" in message
    assert caught.value.beanie_hint == (
        "Add an empty root class with Settings.is_root = True and let each "
        "of the classes inherit it."
    )

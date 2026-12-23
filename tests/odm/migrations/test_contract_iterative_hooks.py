"""Contract for output-model hooks in `iterative_migration`.

The migration writes each document with a replace by id, so ValidateOnSave
hooks run first (as `replace` did in 2.2.0), then the hooks of the Replace
event, before and after, once per document. No other event runs: not Insert,
not Save, not SaveChanges, not Update, not Delete. With `run_actions=False`
no hook runs at all.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from beanie import Document
from beanie._odm.database_context import bound_database
from beanie._odm.utils.init.orchestrator import Initializer
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Save,
    SaveChanges,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.exceptions import MigrationDefinitionError
from beanie.migrations import iterative_migration
from tests.support.database import init, scratch_database

pytestmark = pytest.mark.contract

SEEN: list[tuple[str, str]] = []
BEFORE_STORED: list[str | None] = []
AFTER_STORED: list[str | None] = []


class BoomError(Exception):
    pass


class ExplodingSource(Document):
    label: str


class ExplodingTarget(Document):
    title: str

    @before_event(Replace)
    def explode(self) -> None:
        raise BoomError


class OldHookNote(Document):
    label: str

    class Settings:
        name = "hook_notes"


class HookNote(Document):
    title: str
    stamp: str = ""

    class Settings:
        name = "hook_notes"

    @before_event(Replace)
    async def before_replace(self) -> None:
        SEEN.append(("before_replace", self.title))
        row = await self.get_pymongo_collection().find_one({"_id": self.id})
        BEFORE_STORED.append((row or {}).get("title"))
        self.stamp = "stamped"

    @after_event(Replace)
    async def after_replace(self) -> None:
        SEEN.append(("after_replace", self.title))
        row = await self.get_pymongo_collection().find_one({"_id": self.id})
        AFTER_STORED.append((row or {}).get("title"))

    @before_event(Insert)
    def before_insert(self) -> None:
        SEEN.append(("before_insert", self.title))

    @after_event(Insert)
    def after_insert(self) -> None:
        SEEN.append(("after_insert", self.title))

    @before_event(Save)
    def before_save(self) -> None:
        SEEN.append(("before_save", self.title))

    @after_event(ValidateOnSave)
    def after_validate(self) -> None:
        SEEN.append(("after_validate", self.title))

    @before_event(ValidateOnSave)
    def before_validate(self) -> None:
        SEEN.append(("before_validate", self.title))

    @after_event(SaveChanges, Update, Delete)
    def after_others(self) -> None:
        SEEN.append(("after_others", self.title))

    @before_event(SaveChanges, Update, Delete)
    def before_others(self) -> None:
        SEEN.append(("before_others", self.title))


@asynccontextmanager
async def _hook_collection() -> AsyncIterator[Any]:
    SEEN.clear()
    BEFORE_STORED.clear()
    AFTER_STORED.clear()
    async with scratch_database("hook_actions") as database:
        initializer = Initializer(
            database=database,
            document_models=[OldHookNote, HookNote],
            shared_collections=True,
        )
        with bound_database(database):
            await initializer
            collection = OldHookNote.get_pymongo_collection()
            await collection.insert_many({"label": f"n{i}"} for i in range(3))
            yield collection


async def _relabel(
    input_document: OldHookNote, output_document: HookNote
) -> None:
    await asyncio.sleep(0)
    output_document.title = input_document.label


async def _stored(collection: Any) -> list[dict[str, Any]]:
    return [doc async for doc in collection.find({}).sort("title")]


async def test_replace_hooks_run_before_and_after_for_each_document() -> None:
    async with _hook_collection():
        await iterative_migration()(_relabel).run(session=None)

    before = sorted(
        title for event, title in SEEN if event == "before_replace"
    )
    after = sorted(title for event, title in SEEN if event == "after_replace")
    assert before == after == ["n0", "n1", "n2"]


async def test_no_other_event_runs() -> None:
    async with _hook_collection():
        await iterative_migration()(_relabel).run(session=None)

    names = {event for event, _ in SEEN}
    assert names == {
        "before_validate",
        "before_replace",
        "after_replace",
        "after_validate",
    }


async def test_validate_on_save_hooks_run_before_replace_hooks() -> None:
    async with _hook_collection():
        await iterative_migration()(_relabel).run(session=None)

    for title in ("n0", "n1", "n2"):
        order = [event for event, seen_title in SEEN if seen_title == title]
        assert order.index("before_validate") < order.index("after_validate")
        assert order.index("after_validate") < order.index("before_replace")


async def test_a_before_hook_may_change_the_document_that_is_written() -> None:
    async with _hook_collection() as collection:
        await iterative_migration()(_relabel).run(session=None)
        rows = await _stored(collection)

    assert [row["stamp"] for row in rows] == ["stamped"] * 3


async def test_before_hooks_run_before_the_write_and_after_hooks_after_it() -> (
    None
):
    async with _hook_collection():
        await iterative_migration(batch_size=3)(_relabel).run(session=None)

    assert [event for event, _ in SEEN if event.endswith("_replace")] == [
        "before_replace"
    ] * 3 + ["after_replace"] * 3
    assert sorted(AFTER_STORED) == ["n0", "n1", "n2"]
    assert BEFORE_STORED == [None, None, None]


async def test_run_actions_false_runs_no_hook() -> None:
    async with _hook_collection() as collection:
        await iterative_migration(run_actions=False)(_relabel).run(
            session=None
        )
        rows = await _stored(collection)

    assert SEEN == []
    assert [row["title"] for row in rows] == ["n0", "n1", "n2"]
    assert [row["stamp"] for row in rows] == [""] * 3


def test_run_actions_true_is_the_default() -> None:
    migration = iterative_migration()(_relabel)
    assert migration.run_actions is True


async def test_a_failing_before_hook_leaves_its_batch_unwritten() -> None:
    async with init(ExplodingSource, ExplodingTarget):
        source = ExplodingSource.get_pymongo_collection()
        target = ExplodingTarget.get_pymongo_collection()
        await source.insert_many({"label": f"n{i}"} for i in range(2))

        async def convert(
            input_document: ExplodingSource,
            output_document: ExplodingTarget,
        ) -> None:
            await asyncio.sleep(0)
            output_document.title = input_document.label

        with pytest.raises(BoomError):
            await iterative_migration()(convert).run(session=None)

        assert sorted([doc["label"] async for doc in source.find({})]) == [
            "n0",
            "n1",
        ]
        assert await target.count_documents({}) == 0


@pytest.mark.parametrize("value", [1, 0, "yes", None])
def test_run_actions_must_be_a_bool(value: Any) -> None:
    with pytest.raises(MigrationDefinitionError) as caught:
        iterative_migration(run_actions=value)
    assert "run_actions" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "run_actions=True or run_actions=False" in caught.value.beanie_hint

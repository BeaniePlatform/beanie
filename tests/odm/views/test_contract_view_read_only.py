"""Contract tests for read-only View guarantees: no write or get methods,
query write verbs refused before any server command, raw pymongo write raises
WriteError, fast_start=True raises NotSupportedError, and
ViewNotInitializedError on uninitialized views and subclasses."""

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.errors import WriteError

from beanie import Document, View
from beanie._odm.enums import ModelType
from beanie.exceptions import (
    BeanieError,
    NotSupportedError,
    StateError,
    ViewNotInitializedError,
)
from tests.support.commands import CommandLog
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.contract


class Animal(Document):
    age: int = 0


class AnimalView(View):
    age: int = 0

    class Settings:
        source = Animal
        pipeline = [{"$match": {}}]


class UnboundAnimalView(View):
    age: int = 0

    class Settings:
        source = "unbound_animals"
        pipeline = []


WRITE_VERBS: dict[str, Callable[[], Any]] = {
    "find().update": lambda: AnimalView.find().update({"$set": {"age": 2}}),
    "find().update_many": lambda: AnimalView.find().update_many(
        {"$set": {"age": 2}}
    ),
    "find().upsert": lambda: AnimalView.find().upsert(
        {"$set": {"age": 2}}, on_insert=AnimalView(age=1)
    ),
    "find().delete": lambda: AnimalView.find().delete(),
    "find().delete_many": lambda: AnimalView.find().delete_many(),
    "find_one().update_one": lambda: AnimalView.find_one().update_one(
        {"$set": {"age": 2}}
    ),
    "find_one().delete_one": lambda: AnimalView.find_one().delete_one(),
    "find_one().replace_one": lambda: AnimalView.find_one().replace_one(
        AnimalView(age=3)
    ),
}


def test_view_has_no_write_or_get_methods() -> None:
    assert UnboundAnimalView.beanie_model.model_type is ModelType.View
    for method in (
        "insert",
        "save",
        "update",
        "replace",
        "delete",
        "get",
        "refresh",
        "sync",
    ):
        assert not hasattr(View, method)


def test_uninitialized_view_raises_view_not_initialized_error() -> None:
    with pytest.raises(ViewNotInitializedError) as caught:
        UnboundAnimalView.beanie_model.settings

    assert isinstance(caught.value, BeanieError)
    assert isinstance(caught.value, StateError)
    assert "UnboundAnimalView" in str(caught.value)
    assert "not initialized" in str(caught.value).lower()
    assert caught.value.beanie_hint
    assert "init_beanie" in caught.value.beanie_hint


async def test_subclass_of_initialized_view_requires_own_init() -> None:
    class BaseAnimalView(View):
        age: int = 0

        class Settings:
            source = Animal
            pipeline = [{"$match": {}}]

    class ChildAnimalView(BaseAnimalView):
        pass

    async with init(Animal, BaseAnimalView):
        assert BaseAnimalView.beanie_model.settings.name == "BaseAnimalView"
        assert ChildAnimalView.beanie_model.model_type is ModelType.View
        with pytest.raises(ViewNotInitializedError) as caught:
            ChildAnimalView.beanie_model.settings
        assert "ChildAnimalView" in str(caught.value)
        assert "not initialized" in str(caught.value).lower()
        assert caught.value.beanie_hint
        assert "init_beanie" in caught.value.beanie_hint


@pytest.mark.parametrize("verb", sorted(WRITE_VERBS))
async def test_write_query_verb_on_view_refused_before_any_command(
    verb: str,
) -> None:
    log = CommandLog()
    async with scratch_database("view_ro", listeners=[log]) as database:
        await init_on(database, Animal, AnimalView)
        await Animal(age=1).insert()
        log.clear()

        with pytest.raises(NotSupportedError) as caught:
            WRITE_VERBS[verb]()

        assert "view" in str(caught.value).lower()
        assert caught.value.beanie_hint
        assert log.names == []


async def test_source_document_write_verbs_and_view_reads_work() -> None:
    async with init(Animal, AnimalView):
        await Animal(age=1).insert()
        assert [row.age for row in await AnimalView.find().to_list()] == [1]

        assert (
            await Animal.find().update({"$set": {"age": 5}})
        ).modified_count == 1
        assert (
            await Animal.find_one().replace_one(Animal(age=6))
        ).modified_count == 1
        assert [row.age for row in await AnimalView.find().to_list()] == [6]
        assert (await Animal.find().delete()).deleted_count == 1
        assert await AnimalView.find().to_list() == []


async def test_raw_pymongo_write_to_view_raises_write_error() -> None:
    async with init(Animal, AnimalView) as env:
        with pytest.raises(WriteError):
            await env.database["AnimalView"].insert_one({"age": 9})


async def test_fast_start_with_view_raises_not_supported_error() -> None:
    async with scratch_database("view_fast_start") as database:
        with pytest.raises(NotSupportedError) as caught:
            await init_on(database, Animal, AnimalView, fast_start=True)

        assert "fast_start" in str(caught.value)
        assert "AnimalView" in str(caught.value)
        assert caught.value.beanie_hint

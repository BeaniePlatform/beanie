"""A collection of a root class with children is written through the class its
documents name: the class id picks the child, so a child insert validates and
saves as the child, and an unknown class id is refused with a hint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.utils.parsing import class_key_of, class_of_row
from beanie.exceptions import PolicyError, UnknownClassValueError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

COLLECTION = "poly_animals"


class Animal(Document):
    name: str = ""

    class Settings:
        name = COLLECTION
        is_root = True
        use_state_management = True
        use_soft_delete = True


class Dog(Animal):
    barks: bool = False


class Puppy(Dog):
    age_weeks: int = 0


class Cat(Animal):
    lives: int = 9


@pytest.fixture
async def env() -> AsyncIterator[tuple[AsyncDatabase[Any], DataService]]:
    async with scratch_database("poly") as db:
        await init_on(db, Animal, Dog, Puppy, Cat)
        service = DataService(
            db,
            Policy(mode=Mode.FULL, allow_hard_delete=True),
            audit=MemoryAudit(),
            models={COLLECTION: Animal},
            run_hooks={COLLECTION},
        )
        yield db, service


async def test_a_child_is_inserted_by_its_class_id(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    result = await service.insert(
        COLLECTION,
        [
            {"_class_id": "Animal.Dog", "name": "rex", "barks": True},
            {"_class_id": "Animal.Dog.Puppy", "name": "bit", "age_weeks": 8},
            {"name": "plain"},
        ],
    )
    assert result.affected == 3
    rows = {row["name"]: row async for row in db[COLLECTION].find({})}
    assert rows["rex"]["_class_id"] == "Animal.Dog"
    assert rows["rex"]["barks"] is True
    assert rows["bit"]["_class_id"] == "Animal.Dog.Puppy"
    assert rows["bit"]["age_weeks"] == 8
    found = await Animal.find({"name": "rex"}, with_children=True).to_list()
    assert type(found[0]) is Dog


async def test_a_child_given_as_the_model_stands_for_its_root(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, _ = env
    by_child = DataService(
        db, Policy(mode=Mode.FULL), models={COLLECTION: Dog}
    )
    assert by_child.models == {COLLECTION: Animal}
    await by_child.insert(COLLECTION, [{"_class_id": "Animal.Cat"}])
    row = await db[COLLECTION].find_one({})
    assert row is not None
    assert row["_class_id"] == "Animal.Cat"


async def test_a_field_of_another_child_is_still_refused(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    with pytest.raises(PolicyError) as error:
        await service.insert(
            COLLECTION, [{"_class_id": "Animal.Dog", "lives": 3}]
        )
    assert "undeclared fields: lives" in str(error.value)
    assert await db[COLLECTION].count_documents({}) == 0


async def test_an_unknown_class_id_is_refused_with_a_hint(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    with pytest.raises(PolicyError) as error:
        await service.insert(
            COLLECTION, [{"_class_id": "Animal.Bird", "name": "x"}]
        )
    assert "Animal.Bird" in str(error.value)
    assert isinstance(error.value.__cause__, UnknownClassValueError)
    assert "Animal.Dog.Puppy" in (error.value.beanie_hint or "")
    assert await db[COLLECTION].count_documents({}) == 0


async def test_a_change_of_a_child_keeps_its_class(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Dog(name="rex").insert()
    result = await service.change(
        COLLECTION, {"name": "rex"}, {"barks": True, "name": "max"}
    )
    assert result.affected == 1
    row = await db[COLLECTION].find_one({"name": "max"})
    assert row is not None
    assert row["_class_id"] == "Animal.Dog"
    assert row["barks"] is True


async def test_a_child_is_deleted_and_restored(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Cat(name="tom").insert()
    deleted = await service.delete(COLLECTION, {"name": "tom"})
    assert deleted.affected == 1
    row = await db[COLLECTION].find_one({"name": "tom"})
    assert row is not None
    assert row["_deleted_at"] is not None
    restored = await service.restore(COLLECTION, {"name": "tom"})
    assert restored.affected == 1
    row = await db[COLLECTION].find_one({"name": "tom"})
    assert row is not None
    assert row["_deleted_at"] is None
    assert row["_class_id"] == "Animal.Cat"


async def test_describe_lists_the_children_and_explains_the_class_id(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    box = Toolbox(
        service,
        models={m.__name__: m for m in (Animal, Dog, Puppy, Cat)},
    )
    page = await box.call("describe", {"topic": "models"})
    assert page["ok"] is True
    by_name = {entry["model"]: entry for entry in page["models"]}
    assert by_name["Animal"]["class_key"] == "_class_id"
    assert by_name["Animal"]["class_id"] == "Animal"
    assert by_name["Animal"]["children"] == {
        "Animal.Cat": "Cat",
        "Animal.Dog": "Dog",
        "Animal.Dog.Puppy": "Puppy",
    }
    assert "parent" not in by_name["Animal"]
    assert by_name["Dog"]["parent"] == "Animal"
    assert by_name["Dog"]["children"] == {"Animal.Dog.Puppy": "Puppy"}
    assert by_name["Puppy"]["class_id"] == "Animal.Dog.Puppy"
    assert by_name["Puppy"]["parent"] == "Dog"
    assert "children" not in by_name["Puppy"]
    assert "children" not in by_name["Cat"]
    assert "_class_id" in page["next"]
    detail = await box.call("describe", {"topic": "models", "model": "Dog"})
    assert detail["class_key"] == "_class_id"
    assert detail["class_id"] == "Animal.Dog"
    assert detail["parent"] == "Animal"
    assert detail["children"] == {"Animal.Dog.Puppy": "Puppy"}
    assert "'_class_id'" in detail["class_note"]
    assert "Animal.Dog" in str(page["models"])


async def test_the_tool_inserts_a_child_by_its_class_id(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    box = Toolbox(service, models={"Animal": Animal, "Dog": Dog})
    answer = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": COLLECTION,
            "documents": [
                {"_class_id": "Animal.Dog", "name": "rex", "barks": True}
            ],
        },
    )
    assert answer["ok"] is True, answer
    row = await db[COLLECTION].find_one({"name": "rex"})
    assert row is not None
    assert row["_class_id"] == "Animal.Dog"


async def _mixed_rows(db: AsyncDatabase[Any]) -> DataService:
    await init_on(db, Animal, Dog, Puppy, Cat)
    await Dog(name="a", barks=True).insert()
    await Dog(name="b", barks=True).insert()
    await Animal(name="root").insert()
    return DataService(
        db,
        Policy(mode=Mode.FULL),
        journal=Journal(db),
        models={COLLECTION: Puppy},
    )


async def test_a_change_refused_for_one_class_writes_nothing() -> None:
    async with scratch_database("poly_mixed") as db:
        service = await _mixed_rows(db)
        with pytest.raises(PolicyError) as error:
            await service.change(
                COLLECTION,
                {"name": {"$exists": True}},
                {"barks": False},
                many=True,
            )
        assert "undeclared fields: barks" in str(error.value)
        barking = await db[COLLECTION].count_documents({"barks": True})
        assert barking == 2
        assert (
            await db[journal_collection("_beanie_admin")].count_documents(
                {"security": False}
            )
            == 0
        )


async def test_a_dry_run_refuses_a_change_like_the_write() -> None:
    async with scratch_database("poly_mixed") as db:
        service = await _mixed_rows(db)
        with pytest.raises(PolicyError) as error:
            await service.change(
                COLLECTION,
                {"name": {"$exists": True}},
                {"barks": False},
                many=True,
                dry_run=True,
            )
        assert "undeclared fields: barks" in str(error.value)


async def test_a_change_of_a_field_of_the_classes_it_reaches_is_written() -> (
    None
):
    async with scratch_database("poly_mixed") as db:
        service = await _mixed_rows(db)
        result = await service.change(
            COLLECTION, {"barks": True}, {"barks": False}, many=True
        )
        assert result.affected == 2
        assert await db[COLLECTION].count_documents({"barks": False}) == 2


async def test_describe_leaves_a_plain_model_without_family_entries() -> None:
    async with scratch_database("poly_plain") as db:
        await init_on(db, Plain)
        box = Toolbox(
            DataService(
                db, Policy(mode=Mode.FULL), models={"poly_plain": Plain}
            ),
            models={"Plain": Plain},
        )
        page = await box.call("describe", {"topic": "models"})
        (entry,) = page["models"]
        assert "class_key" not in entry
        assert "class_id" not in entry
        assert "_class_id" not in page["next"]


class Plain(Document):
    label: str = ""

    class Settings:
        name = "poly_plain"


async def test_the_class_of_a_row_is_the_class_it_names() -> None:
    async with scratch_database("poly_rule") as db:
        await init_on(db, Animal, Dog, Puppy, Cat, Plain)
        assert class_of_row(Animal, {"_class_id": "Animal.Dog"}) is Dog
        assert class_of_row(Animal, {"_class_id": "Animal"}) is Animal
        assert class_of_row(Animal, {"name": "x"}) is Animal
        assert class_of_row(Dog, {"_class_id": "Animal.Dog.Puppy"}) is Puppy
        assert class_of_row(Plain, {"_class_id": "nothing"}) is Plain
        assert class_key_of(Animal) == "_class_id"
        assert class_key_of(Plain) is None
        with pytest.raises(UnknownClassValueError):
            class_of_row(Animal, {"_class_id": "Animal.Bird"})

"""Soft delete: `with_deleted`, `restore()`, a repeated delete and a delete on
a query (rows D6, D10, D11, D19, D21, D22). Every find method takes
`with_deleted=True` to see deleted documents too. `restore()` brings a
deleted document back, a second `delete()` does nothing, and a delete on a
query marks the rows instead of removing them."""

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Animal(Document):
    name: str

    class Settings:
        use_soft_delete = True
        is_root = True


class Dog(Animal):
    pass


class Cat(Animal):
    pass


class Pebble(Document):
    name: str


class NameView(BaseModel):
    name: str


@pytest.fixture
async def database():
    async with init(Animal, Dog, Cat, Pebble) as database:
        yield database


async def _names(query) -> list[str]:
    return sorted(doc.name for doc in await query.to_list())


# with_deleted


async def test_find_methods_hide_deleted_documents_by_default(database):
    rex = await Dog(name="rex").insert()
    await Dog(name="fido").insert()
    await rex.delete()

    assert await _names(Dog.find_many()) == ["fido"]
    assert await _names(Dog.find()) == ["fido"]
    assert await _names(Dog.find_all()) == ["fido"]
    assert await _names(Dog.all()) == ["fido"]
    assert await Dog.find_one(Dog.name == "rex") is None


@pytest.mark.parametrize("method", ["find", "find_many", "find_all", "all"])
async def test_with_deleted_shows_deleted_documents(database, method):
    rex = await Dog(name="rex").insert()
    await Dog(name="fido").insert()
    await rex.delete()

    query = getattr(Dog, method)(with_deleted=True)
    assert await _names(query) == ["fido", "rex"]


async def test_find_one_with_deleted_finds_one_deleted_document(database):
    rex = await Dog(name="rex").insert()
    await rex.delete()

    found = await Dog.find_one(Dog.name == "rex", with_deleted=True)
    assert found is not None
    assert found.id == rex.id
    assert found.is_deleted()


async def test_with_deleted_keeps_the_class_filter(database):
    rex = await Dog(name="rex").insert()
    tom = await Cat(name="tom").insert()
    await rex.delete()
    await tom.delete()

    assert await _names(Dog.find_many(with_deleted=True)) == ["rex"]
    assert await _names(Cat.find_many(with_deleted=True)) == ["tom"]
    assert await _names(
        Animal.find_many(with_deleted=True, with_children=True)
    ) == ["rex", "tom"]


async def test_with_deleted_works_with_a_projection(database):
    rex = await Dog(name="rex").insert()
    await rex.delete()

    rows = await Dog.find_many(
        with_deleted=True, projection_model=NameView
    ).to_list()
    assert [row.name for row in rows] == ["rex"]


# restore and repeated delete


async def test_restore_brings_a_deleted_document_back(database):
    rex = await Dog(name="rex").insert()
    await rex.delete()
    assert await _names(Dog.find_many()) == []

    await rex.restore()

    assert rex.beanie_state.deleted_at is None
    assert not rex.is_deleted()
    assert await _names(Dog.find_many()) == ["rex"]


async def test_a_restored_document_can_be_saved_and_updated(database):
    rex = await Dog(name="rex").insert()
    await rex.delete()
    await rex.restore()

    rex.name = "rex2"
    await rex.save()
    await rex.set({Dog.name: "rex3"})

    found = await Dog.find_one(Dog.id == rex.id)
    assert found is not None
    assert found.name == "rex3"


async def test_restore_of_a_live_document_does_nothing(database):
    rex = await Dog(name="rex").insert()
    await rex.restore()
    assert rex.beanie_state.deleted_at is None
    assert await _names(Dog.find_many()) == ["rex"]


async def test_a_second_delete_does_nothing(database):
    rex = await Dog(name="rex").insert()
    await rex.delete()
    first = rex.beanie_state.deleted_at

    assert (await rex.delete()).deleted_count == 0

    assert rex.beanie_state.deleted_at == first
    stored = await Dog.find_one(Dog.id == rex.id, with_deleted=True)
    assert stored is not None
    assert stored.beanie_state.deleted_at is not None
    assert await Dog.find_many(with_deleted=True).count() == 1


# delete on a query


async def test_delete_on_a_query_marks_the_rows(database):
    await Dog(name="rex").insert()
    await Dog(name="fido").insert()

    await Dog.find(Dog.name == "rex").delete()

    assert await _names(Dog.find_many()) == ["fido"]
    rows = await Dog.find_many(with_deleted=True).to_list()
    assert sorted(row.name for row in rows) == ["fido", "rex"]
    deleted = [row for row in rows if row.is_deleted()]
    assert [row.name for row in deleted] == ["rex"]


async def test_delete_one_on_a_query_marks_one_row(database):
    await Dog(name="rex").insert()
    await Dog(name="rex").insert()

    await Dog.find_one(Dog.name == "rex").delete()

    assert await Dog.find_many().count() == 1
    assert await Dog.find_many(with_deleted=True).count() == 2


async def test_delete_on_a_query_of_a_plain_model_still_removes_rows(database):
    await Pebble(name="a").insert()
    await Pebble.find(Pebble.name == "a").delete()
    assert await Pebble.find_many().count() == 0

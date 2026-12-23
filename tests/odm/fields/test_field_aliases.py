"""docs/odm/defining-a-document.md "Fields": a field with an `alias` is built by
the alias or by its name, stored under the alias, found by its Python name in a
query, and dumped by the alias only when asked."""

import pytest
from pydantic import Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Person(Document):
    full_name: str = Field(alias="fullName")


def test_a_field_is_built_by_its_alias_and_by_its_name():
    assert Person(fullName="Ann").full_name == "Ann"
    assert Person(full_name="Ann").full_name == "Ann"


async def test_a_field_is_stored_under_its_alias():
    async with init(Person):
        person = await Person(full_name="Ann").insert()
        row = await Person.get_pymongo_collection().find_one({})

    assert row == {"_id": person.id, "fullName": "Ann"}


async def test_a_query_finds_the_field_by_its_name_and_by_the_stored_key():
    async with init(Person):
        await Person(full_name="Ann").insert()

        by_field = await Person.find(Person.full_name == "Ann").to_list()
        by_key = await Person.find({"fullName": "Ann"}).to_list()
        by_name = await Person.find({"full_name": "Ann"}).to_list()

    assert len(by_field) == 1
    assert len(by_key) == 1
    assert by_name == []


async def test_a_dump_uses_the_alias_only_when_asked():
    async with init(Person):
        person = await Person(full_name="Ann").insert()

        assert person.model_dump() == {"id": person.id, "full_name": "Ann"}
        assert person.model_dump(by_alias=True) == {
            "_id": person.id,
            "fullName": "Ann",
        }


async def test_the_reference_to_an_aliased_field_is_the_stored_key():
    async with init(Person):
        assert str(Person.full_name) == "fullName"

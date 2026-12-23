"""docs/odm/defining-a-document.md "Fields" and "The id field": inside a
document the id class is `BeanieObjectId`, a `PydanticObjectId` field is stored
as a BSON ObjectId whatever form it was given in, and `Document.get` takes the
text of an id."""

import pytest
from bson import ObjectId

from beanie import Document
from beanie.fields import BeanieObjectId, PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str


class Pet(Document):
    name: str
    owner_id: PydanticObjectId | None = None


async def test_the_id_of_a_document_is_the_id_class_after_insert():
    async with init(Owner):
        owner = Owner(name="Ann")
        assert owner.id is None

        await owner.insert()

    assert type(owner.id) is BeanieObjectId
    assert isinstance(owner.id, ObjectId)


async def test_a_reference_given_as_upper_case_text_is_stored_as_an_object_id():
    async with init(Owner, Pet):
        owner = await Owner(name="Ann").insert()
        pet = await Pet(name="Rex", owner_id=str(owner.id).upper()).insert()
        row = await Pet.get_pymongo_collection().find_one({})

    assert type(pet.owner_id) is BeanieObjectId
    assert row is not None
    assert type(row["owner_id"]) is ObjectId
    assert row["owner_id"] == owner.id


async def test_get_takes_the_text_of_an_id():
    async with init(Owner):
        owner = await Owner(name="Ann").insert()

        found = await Owner.get(str(owner.id))

    assert found is not None
    assert found.name == "Ann"


async def test_a_query_by_the_object_id_finds_the_row_that_holds_it():
    async with init(Owner, Pet):
        owner = await Owner(name="Ann").insert()
        await Pet(name="Rex", owner_id=str(owner.id).upper()).insert()

        found = await Pet.find(Pet.owner_id == owner.id).to_list()

    assert [pet.name for pet in found] == ["Rex"]

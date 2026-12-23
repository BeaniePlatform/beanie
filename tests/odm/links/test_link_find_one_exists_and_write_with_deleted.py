"""A find_one that follows links sees the documents marked deleted when it is
asked to (with_deleted=True) and not otherwise: the flag travels to the query
that answers `exists()` with links and to the read of the ids of a write
through a link."""

import pytest

from beanie import Document
from beanie.fields import Link
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str = ""


class Pet(Document):
    name: str = ""
    n: int = 0
    owner: Link[Owner]

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Owner, Pet) as database:
        owner = await Owner(name="ann").insert()
        pet = await Pet(name="rex", owner=owner).insert()
        await pet.delete()
        yield database


async def test_exists_with_links_sees_a_deleted_document_only_when_asked(
    database,
):
    asked = Pet.find_one(
        Pet.name == "rex", fetch_links=True, with_deleted=True
    )
    not_asked = Pet.find_one(Pet.name == "rex", fetch_links=True)
    assert await asked.exists() is True
    assert await not_asked.exists() is False


async def test_a_write_through_a_link_reaches_a_deleted_document_only_when_asked(
    database,
):
    plain = Pet.find_one(Pet.owner.name == "ann")
    await plain.update(Set({Pet.n: 5}))
    raw = await Pet.get_pymongo_collection().find_one({})
    assert raw is not None
    assert raw["n"] == 0
    asked = Pet.find_one(Pet.owner.name == "ann", with_deleted=True)
    await asked.update(Set({Pet.n: 7}))
    raw = await Pet.get_pymongo_collection().find_one({})
    assert raw is not None
    assert raw["n"] == 7

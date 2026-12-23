"""A `BackLink[Child]` lists the rows of the class `Child` (and its children)
that point back, not a row of a sibling class that holds the same value in the
same field."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str
    dogs: list[BackLink["Dog"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )
    cats: list[BackLink["Cat"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )
    first_dog: BackLink["Dog"] | None = Field(
        default=None, json_schema_extra={"original_field": "owner"}
    )
    pets: list[BackLink["Pet"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )


class Pet(Document):
    name: str
    owner: Link[Owner]

    class Settings:
        is_root = True


class Dog(Pet):
    pass


class Puppy(Dog):
    pass


class Cat(Pet):
    pass


@pytest.fixture
async def world():
    async with init(Owner, Pet, Dog, Puppy, Cat):
        owner = await Owner(name="ann").insert()
        for cls, name in (
            (Cat, "cat"),
            (Dog, "dog"),
            (Puppy, "puppy"),
            (Pet, "plain"),
        ):
            await cls(name=name, owner=owner).insert()
        yield owner


async def test_a_list_of_back_links_has_only_its_class_and_children(world):
    found = await Owner.get(world.id, fetch_links=True)
    assert sorted(p.name for p in found.dogs) == ["dog", "puppy"]
    assert sorted(p.name for p in found.cats) == ["cat"]


async def test_a_single_back_link_is_a_row_of_its_class(world):
    # the cat row was written first, so a lookup that ignores the class
    # would give the cat
    found = await Owner.get(world.id, fetch_links=True)
    assert found.first_dog is not None
    assert isinstance(found.first_dog, Dog)


async def test_a_root_back_link_has_the_whole_family(world):
    found = await Owner.get(world.id, fetch_links=True)
    assert sorted(p.name for p in found.pets) == [
        "cat",
        "dog",
        "plain",
        "puppy",
    ]


async def test_a_single_back_link_ignores_a_sibling_class(world):
    lonely = await Owner(name="bob").insert()
    await Cat(name="stray", owner=lonely).insert()
    found = await Owner.get(lonely.id, fetch_links=True)
    assert found.first_dog is None


async def test_fetch_link_gives_the_same_rows_as_fetch_links(world):
    by_lookup = await Owner.get(world.id, fetch_links=True)
    one = await Owner.get(world.id)
    await one.fetch_link("dogs")
    assert sorted(p.name for p in one.dogs) == sorted(
        p.name for p in by_lookup.dogs
    )
    assert sorted(p.name for p in one.dogs) == ["dog", "puppy"]


async def test_fetch_link_of_a_single_back_link_is_the_class(world):
    one = await Owner.get(world.id)
    await one.fetch_link("first_dog")
    assert isinstance(one.first_dog, Dog)

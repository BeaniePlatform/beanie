"""A target that the call lists passes in every form (class, string, optional,
list, annotated, embedded, view, back link), in any order, and a class that no
link points to needs no place in the list."""

from typing import Annotated

import pytest
from pydantic import Field

from beanie import Document, View
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Pet(Document):
    name: str = ""


class Toy(Document):
    name: str = ""


class OwnerByClass(Document):
    pet: Link[Pet]


class OwnerByString(Document):
    pet: Link["Pet"]


class OwnerByOptional(Document):
    pet: Link[Pet] | None = None


class OwnerToAnyDocument(Document):
    other: Link[Document] | None = None


class OwnerToAnyView(Document):
    other: Link[View] | None = None


class OwnerByList(Document):
    pets: list[Link[Pet]] = []


class OwnerByOptionalList(Document):
    pets: list[Link[Pet]] | None = None


class OwnerByStringList(Document):
    pets: list[Link["Pet"]] = []


class OwnerByAnnotated(Document):
    pet: Annotated[Link[Pet], Field(description="the pet")]


class Staff(Document):
    boss: Link["Boss"]


class Boss(Document):
    staff: list[BackLink[Staff]] = Field(
        default_factory=list, json_schema_extra={"original_field": "boss"}
    )


class OwnerView(View):
    pet: Link[Toy] | None = None

    class Settings:
        source = OwnerByClass
        pipeline = []


FORMS = [
    pytest.param(OwnerByClass, id="class"),
    pytest.param(OwnerByString, id="string"),
    pytest.param(OwnerByOptional, id="optional"),
    pytest.param(OwnerByList, id="list"),
    pytest.param(OwnerByOptionalList, id="optional-list"),
    pytest.param(OwnerByStringList, id="string-list"),
    pytest.param(OwnerByAnnotated, id="annotated"),
]


@pytest.mark.parametrize("owner", FORMS)
async def test_a_listed_target_passes_in_every_form(owner):
    async with init(owner, Pet):
        pass


async def test_a_class_link_whose_target_is_listed_works():
    async with init(OwnerByClass, Pet):
        pet = await Pet(name="rex").insert()
        owner = await OwnerByClass(pet=pet).insert()
        found = await OwnerByClass.get(owner.id, fetch_links=True)
        assert found is not None
        assert found.pet.name == "rex"


async def test_the_target_may_come_later_in_the_same_call():
    async with init(OwnerByClass, OwnerByString, Pet):
        pass


async def test_the_target_may_come_first_in_the_same_call():
    async with init(Pet, OwnerByClass, OwnerByString):
        pass


async def test_a_listed_dotted_path_counts_as_listed():
    async with init(OwnerByClass, f"{Pet.__module__}.Pet"):
        pass


async def test_a_class_never_used_as_a_link_target_may_stay_unlisted():
    """The rule is about the targets of links: a class that no link of the
    listed classes points to needs no place in the list."""
    async with init(Toy):
        pass


async def test_a_back_link_passes_when_both_sides_are_listed():
    async with init(Boss, Staff):
        pass


async def test_a_link_of_a_view_passes_when_the_target_is_listed():
    async with init(OwnerView, OwnerByClass, Pet, Toy):
        pass


@pytest.mark.parametrize("owner", [OwnerToAnyDocument, OwnerToAnyView])
async def test_a_link_to_the_document_or_view_base_needs_no_listing(owner):
    """`Link[Document]` and `Link[View]` point to a document of any class: the
    bases are no model of a collection and cannot be listed."""
    async with init(owner):
        pass

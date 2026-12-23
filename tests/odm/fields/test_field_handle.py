"""The references to the fields of a document class (`Shop.title`): a class has
them only after `init_beanie` set it up, a class set up by a later call gets
its own, an earlier one is not changed, and a wrong name deeper in a path is
refused with a did-you-mean text and a hint."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import UnknownFieldError
from tests.support.database import init, init_on

pytestmark = pytest.mark.feature


class Address(BaseModel):
    city: str
    zip_code: str = Field(alias="zip")


class Shop(Document):
    title: str = Field(alias="name")
    address: Address
    tags: list[str] = []


class Parlor(Document):
    name: str = ""


class Depot(Document):
    city: str = ""


def test_a_declared_field_has_no_reference_before_init():
    with pytest.raises(AttributeError) as caught:
        Parlor.name

    assert type(caught.value) is AttributeError
    assert str(caught.value) == "name"


async def test_after_init_a_field_reference_is_the_stored_key():
    async with init(Shop):
        assert str(Shop.title) == "name"
        assert str(Shop.address.zip_code) == "address.zip"
        assert str(Shop.tags[0]) == "tags.0"


async def test_an_unknown_nested_name_is_refused_with_a_suggestion_and_a_hint():
    async with init(Shop):
        with pytest.raises(UnknownFieldError) as caught:
            Shop.address.cty

    assert str(caught.value) == (
        "Shop.address.cty: no field 'cty' in Address, did you mean 'city'?"
    )
    assert caught.value.beanie_hint == (
        "Check the spelling and the kind of each part of the path (field, "
        "dict key, list position) against the fields of the model."
    )


async def test_a_name_after_a_value_without_fields_is_refused():
    async with init(Shop):
        with pytest.raises(UnknownFieldError) as caught:
            Shop.tags.first

    assert str(caught.value) == (
        "Shop.tags.first: 'first' cannot follow: this value has no fields"
    )


async def test_a_typo_in_the_first_name_is_a_plain_attribute_error():
    async with init(Shop):
        with pytest.raises(AttributeError) as caught:
            Shop.titel

    assert type(caught.value) is AttributeError


async def test_a_class_set_up_by_a_later_call_gets_its_own_references():
    async with init(Shop) as throwaway:
        with pytest.raises(AttributeError):
            Depot.city

        await init_on(throwaway.database, Depot)

        assert str(Depot.city) == "city"
        assert str(Shop.title) == "name"

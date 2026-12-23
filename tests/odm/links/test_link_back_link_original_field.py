"""A BackLink whose `original_field` is not a Link field of the target class is
refused at init, naming the class, the field and the wrong name, with the Link
fields of the target in the hint. The name may be the alias of the Link
field."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import InitError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Parent(Document):
    name: str = ""
    plain: int = 0


class Child(Document):
    target: Link[Parent]


class ParentOfChildren(Document):
    children: list[BackLink[Child]] = Field(
        json_schema_extra={"original_field": "target"}
    )


class AliasedChild(Document):
    target: Link[Parent] = Field(alias="tgt")

    model_config = {"populate_by_name": True}


class ParentOfAliasedChildren(Document):
    children: list[BackLink[AliasedChild]] = Field(
        json_schema_extra={"original_field": "tgt"}
    )


async def test_a_correct_back_link_still_initialises():
    async with init(Parent, Child, ParentOfChildren):
        pass


async def test_a_name_that_is_no_field_of_the_target_is_refused():
    class Owner(Document):
        children: list[BackLink[Child]] = Field(
            json_schema_extra={"original_field": "nonexistent"}
        )

    with pytest.raises(InitError) as caught:
        async with init(Parent, Child, Owner):
            pass
    text = str(caught.value)
    assert "Owner" in text
    assert "children" in text
    assert "nonexistent" in text
    assert "Child" in text
    assert "target" in (caught.value.beanie_hint or "")
    assert str(caught.value).endswith(
        "Owner.children: the BackLink says original_field='nonexistent', "
        "which is not a field of Child"
    )
    assert caught.value.beanie_hint == (
        "Name a Link field of Child that points back to Owner: target."
    )


async def test_a_field_of_the_target_that_is_no_link_is_refused():
    class PlainChild(Document):
        size: int = 0

    class PlainOwner(Document):
        children: list[BackLink[PlainChild]] = Field(
            json_schema_extra={"original_field": "size"}
        )

    with pytest.raises(InitError) as caught:
        async with init(PlainChild, PlainOwner):
            pass
    assert "size" in str(caught.value)
    assert "PlainOwner" in str(caught.value)
    assert str(caught.value).endswith(
        "PlainOwner.children: the BackLink says original_field='size', "
        "which is a field of PlainChild that is not a Link"
    )


async def test_the_stored_key_of_the_link_is_a_spelling_that_works():
    # the lookup of a back link accepts the alias of the Link field
    async with init(Parent, AliasedChild, ParentOfAliasedChildren):
        pass

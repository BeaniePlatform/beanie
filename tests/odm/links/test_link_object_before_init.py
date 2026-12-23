"""An object of a class with Link or BackLink fields that is made before
init_beanie is refused with the hint to call init_beanie first. Pydantic wraps
the Beanie error in its own ValidationError: the InitError is in
`.errors()[0]["ctx"]["error"]`. A class without links is made before init as
before."""

import pytest
from pydantic import Field, ValidationError

from beanie import Document
from beanie.exceptions import InitError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Cat(Document):
    name: str = ""


class Owner(Document):
    cat: Link[Cat] | None = None


class OwnerWithCats(Document):
    cats: list[Link[Cat]] = []


class Home(Document):
    owner: BackLink[Owner] | None = Field(
        default=None, json_schema_extra={"original_field": "cat"}
    )


class Plain(Document):
    size: int = 0


@pytest.mark.parametrize(
    "make",
    [
        lambda: Owner(cat=None),
        lambda: Owner(),
        lambda: OwnerWithCats(cats=[]),
        lambda: Home(),
        lambda: Owner.model_validate({"cat": None}),
        lambda: Owner.model_validate_json('{"cat": null}'),
    ],
)
def test_an_object_with_link_fields_before_init_raises(make):
    with pytest.raises(ValidationError) as caught:
        make()
    error = caught.value.errors()[0]["ctx"]["error"]
    assert isinstance(error, InitError)
    assert error.beanie_hint.endswith(".")
    assert "init_beanie" in error.beanie_hint
    assert "document_models" in error.beanie_hint
    assert type(error).__name__ == "InitError"


def test_a_class_without_links_is_made_before_init_as_before():
    assert Plain(size=1).size == 1
    assert Cat(name="tom").name == "tom"


async def test_the_same_objects_are_made_after_init():
    async with init(Cat, Owner, OwnerWithCats, Home, skip_indexes=True):
        assert Owner(cat=None).cat is None
        assert OwnerWithCats(cats=[]).cats == []
        assert Home() is not None


def test_the_error_names_the_class_and_the_way_out():
    with pytest.raises(ValidationError) as caught:
        Owner(cat=None)
    error = caught.value.errors()[0]["ctx"]["error"]
    assert "Owner" in str(error)
    assert "Link" in str(error)
    assert "Owner" in error.beanie_hint
    assert "Owner" in str(caught.value)

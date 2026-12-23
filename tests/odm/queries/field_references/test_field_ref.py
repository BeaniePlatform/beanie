"""A field of a document class is a `FieldRef`, not a `str`: its text is the
stored path, a comparison of it is a query, and the stored name (alias, `_id`)
is used for you (docs/odm/find.md, "A field is a `FieldRef`, not a `str`")."""

import importlib
import operator
import warnings
from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import FieldRef, Link
from beanie.operators import GT, Eq
from tests.support.database import init

pytestmark = pytest.mark.unit


class Door(BaseModel):
    color: str
    tier: str = Field("", alias="tierAlias")


class Place(BaseModel):
    path: str = ""


class Frame(BaseModel):
    door: Door | None = None


class Owner(Document):
    name: str
    tier: str = Field("", alias="tierAlias")


class Product(Document):
    name: str
    price: int = Field(alias="pr")
    door: Door | None = None
    doors: list[Door] = []
    frame: Frame = Frame()
    attrs: dict[str, Any] = {}
    place: Place = Place()
    owner: Link[Owner] | None = None


class Chassis(BaseModel):
    code: str = ""


class Vehicle(Document):
    chassis: Chassis = Chassis()
    parts: list[Chassis] = []


@pytest.fixture
async def database():
    async with init(Product, Owner, Vehicle) as database:
        yield database


def test_the_class_attribute_of_a_document_is_a_field_ref(database):
    assert type(Product.price) is FieldRef
    assert not isinstance(Product.price, str)
    assert str(Product.price) == "pr"
    assert repr(Product.price) == "FieldRef('pr')"


def test_a_reference_is_not_a_string(database):
    assert not isinstance(Product.name, str)
    assert str(Product.name) == "name"
    assert f"${Product.name}" == "$name"
    assert hash(Product.name) == hash("name")


def test_str_of_a_field_is_the_plain_path(database):
    path = str(Product.door) + ".color"

    assert type(path) is str
    assert path == "door.color"
    assert type(str(Product.door.color)) is str
    assert str(Product.door.color) == "door.color"


def test_add_on_a_field_does_not_give_a_string(database):
    assert not isinstance(Product.door + ".color", str)


def test_comparisons_build_query_objects(database):
    assert isinstance(Product.price == 5, Eq)
    assert isinstance(Product.price > 5, GT)
    assert (Product.price == 5).query == {"pr": 5}


def test_two_fields_compare_by_their_names_as_a_bool(database):
    """Between two fields `==` builds a column comparison, and as a bool it
    still says whether they are the same field."""
    assert bool(Product.price == Product.price) is True
    assert bool(Product.price == Product.name) is False
    assert bool(Product.price != Product.name) is True
    assert bool(Product.price != Product.price) is False
    assert Product.price in [Product.name, Product.price]


def test_a_query_keyed_by_fields_equals_a_dict_keyed_by_text(database):
    """Queries hold string keys after compilation; accessing or comparing the
    compiled query dict works with plain text keys."""
    query = (Product.price == 5).query

    assert query == {"pr": 5}
    assert (Product.price == 5)["pr"] == 5


@pytest.mark.parametrize(
    "expr",
    [
        lambda: Product.price == "pr",
        lambda: Product.price == "name",
        lambda: Product.price != "pr",
        lambda: Product.price != "name",
        lambda: Product.price == 5,
        lambda: Product.price != 5,
        lambda: operator.eq(Product.price, None),
        lambda: operator.ne(Product.price, None),
        lambda: operator.eq(Product.price, True),
        lambda: operator.ne(Product.price, False),
    ],
    ids=[
        "eq-same-str",
        "eq-other-str",
        "ne-same-str",
        "ne-other-str",
        "eq-int",
        "ne-int",
        "eq-none",
        "ne-none",
        "eq-bool",
        "ne-bool",
    ],
)
def test_eq_and_ne_bool_raise_query_error_for_non_field_values(database, expr):
    with pytest.raises(QueryError, match="truth value") as caught:
        bool(expr())

    assert "str(" in caught.value.beanie_hint


def test_field_in_list_of_strings_raises_and_str_check_works(database):
    with pytest.raises(QueryError, match="truth value") as caught:
        _ = Product.price in ["name", "pr"]

    assert "str(" in caught.value.beanie_hint
    assert str(Product.price) in ["name", "pr"]
    assert str(Product.price) not in ["name", "title"]


def test_a_field_named_path_is_still_a_field(database):
    """Any public attribute added to `FieldRef` would hide a model field of
    that name, so there is no `.path` helper."""
    assert isinstance(Product.place.path, FieldRef)
    assert str(Product.place.path) == "place.path"


def test_a_nested_field_is_the_dotted_path(database):
    assert str(Product.id) == "_id"
    assert str(Product.name) == "name"
    assert str(Product.door.color) == "door.color"
    assert str(Product.frame.door.color) == "frame.door.color"


def test_the_filter_of_a_field_expression_is_keyed_by_the_stored_name(
    database,
):
    assert Product.find(Product.name == "a").get_filter_query() == {
        "name": "a"
    }
    assert Product.find(Product.door.color == "red").get_filter_query() == {
        "door.color": "red"
    }
    assert Product.find(Product.door.color == "red").find(
        Product.frame.door.color == "blue"
    ).get_filter_query() == {
        "$and": [{"door.color": "red"}, {"frame.door.color": "blue"}]
    }
    assert Product.find(Product.door.color == None).get_filter_query() == {
        "door.color": None
    }


def test_an_aliased_field_uses_the_stored_name(database):
    assert str(Product.price) == "pr"
    assert Product.find(Product.price == 3).get_filter_query() == {"pr": 3}


def test_a_nested_aliased_field_takes_the_python_name_and_the_alias(database):
    assert str(Product.door.tier) == "door.tierAlias"
    assert str(Product.door.tierAlias) == "door.tierAlias"
    assert Product.find(Product.door.tier == "gold").get_filter_query() == {
        "door.tierAlias": "gold"
    }


def test_an_alias_is_resolved_through_a_list_of_models(database):
    assert str(Product.doors.tier) == "doors.tierAlias"
    assert str(Product.doors[0].tier) == "doors.0.tierAlias"


def test_an_alias_is_resolved_through_a_link(database):
    assert str(Product.owner.tier) == "owner.tierAlias"
    assert str(Product.owner.id) == "owner._id"


def test_a_plain_model_field_after_a_model_is_a_field_of_it(database):
    assert str(Vehicle.chassis.code) == "chassis.code"
    assert str(Vehicle.parts.code) == "parts.code"
    assert str(Vehicle.parts[0].code) == "parts.0.code"


def test_expression_field_alias_was_removed() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        old_fields = importlib.import_module("beanie.odm.fields")

    assert not hasattr(old_fields, "ExpressionField")
    assert "ExpressionField" not in old_fields.__all__

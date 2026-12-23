"""A path is checked when it is written: a name the model does not have, or a
subscript that does not fit the kind of the field, raises `UnknownFieldError`
at the attribute (docs/odm/find.md, "Fields are checked when you write
them")."""

from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document
from beanie.exceptions import QueryError, UnknownFieldError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Door(BaseModel):
    color: str
    tier: str = Field("", alias="tierAlias")


class Loose(BaseModel):
    model_config = ConfigDict(extra="allow")
    score: int = 0


class Owner(Document):
    name: str


class Product(Document):
    name: str
    price: int = 0
    door: Door | None = None
    doors: list[Door] = []
    attrs: dict[str, Any] = {}
    by_key: dict[str, Door] = {}
    by_two_keys: dict[str, dict[str, Door]] = {}
    keyed_list: dict[str, list[Door]] = {}
    maybe_keyed: dict[str, Door] | None = None
    anything: Any = None
    loose: Loose = Loose()
    owner: Link[Owner] | None = None
    tags: list[str] = []


@pytest.fixture
async def database():
    async with init(Product, Owner) as database:
        yield database


def test_a_known_name_is_a_reference(database):
    assert str(Product.door.color) == "door.color"


def test_an_unknown_name_raises_at_the_attribute_with_a_hint(database):
    with pytest.raises(UnknownFieldError) as caught:
        Product.door.countri

    message = str(caught.value)
    assert "countri" in message
    assert "Door" in message
    assert "color" in message
    assert caught.value.code == "unknown_name"
    assert caught.value.beanie_hint


def test_it_is_a_query_error_and_an_attribute_error(database):
    with pytest.raises(AttributeError):
        Product.door.countri
    with pytest.raises(QueryError):
        Product.door.countri
    assert not hasattr(Product.door, "countri")
    assert getattr(Product.door, "countri", None) is None
    assert hasattr(Product.door, "color")


def test_an_alias_is_a_known_name(database):
    assert str(Product.door.tierAlias) == "door.tierAlias"


def test_a_list_of_models_is_checked(database):
    with pytest.raises(UnknownFieldError):
        Product.doors.countri
    assert str(Product.doors.color) == "doors.color"


def test_an_optional_model_is_checked(database):
    with pytest.raises(UnknownFieldError):
        Product.door.countri


def test_a_dict_takes_keys_only_by_subscript(database):
    with pytest.raises(UnknownFieldError) as caught:
        Product.attrs.whatever

    assert caught.value.code == "attr_on_dict"
    assert str(Product.attrs["whatever"]["deeper"]) == "attrs.whatever.deeper"


def test_any_and_a_model_with_extra_allow(database):
    assert str(Product.anything["k"]) == "anything.k"
    assert str(Product.loose.whatever.deeper) == "loose.whatever.deeper"


def test_a_name_with_an_underscore_is_not_a_field(database):
    with pytest.raises(UnknownFieldError) as caught:
        Product.door._private

    assert caught.value.code == "underscore"


def test_a_link_is_checked_against_the_linked_model(database):
    with pytest.raises(UnknownFieldError) as caught:
        Product.owner.nope_at_all

    assert "no field 'nope_at_all' in Owner" in str(caught.value)
    assert str(Product.owner.name) == "owner.name"


def test_a_filter_with_a_string_path_is_not_checked(database):
    query = Product.find({"door.nope": 1})

    assert query.get_filter_query() == {"door.nope": 1}


def test_a_model_field_name_right_after_a_dict_is_refused(database):
    """The segment after a dict is a key: write `["tier"]`."""
    with pytest.raises(UnknownFieldError) as caught:
        Product.by_key.tier

    assert "['tier']" in str(caught.value)
    assert str(Product.by_key["tier"]) == "by_key.tier"


def test_the_model_applies_after_the_key_of_a_dict_of_models(database):
    assert str(Product.by_key["k"].color) == "by_key.k.color"
    assert str(Product.by_key["k"].tierAlias) == "by_key.k.tierAlias"


def test_an_alias_is_resolved_through_the_model_after_the_key(database):
    assert str(Product.by_key["k"].tier) == "by_key.k.tierAlias"


def test_a_name_the_model_lacks_after_the_key_raises(database):
    with pytest.raises(UnknownFieldError):
        Product.by_key["k"].countri


def test_two_dicts_take_two_keys(database):
    assert (
        str(Product.by_two_keys["a"]["b"].tier) == "by_two_keys.a.b.tierAlias"
    )
    with pytest.raises(UnknownFieldError):
        Product.by_two_keys["a"]["b"].nope


def test_a_list_under_the_key_is_transparent(database):
    assert str(Product.keyed_list["k"].tier) == "keyed_list.k.tierAlias"


def test_an_optional_dict_is_the_same(database):
    assert str(Product.maybe_keyed["k"].tier) == "maybe_keyed.k.tierAlias"


def test_an_integer_subscript_is_a_position(database):
    assert str(Product.doors[0].color) == "doors.0.color"
    assert str(Product.tags[0]) == "tags.0"


def test_a_subscript_on_a_declared_field_of_a_link_is_refused(database):
    """A key is for a dict: a declared field is an attribute."""
    with pytest.raises(UnknownFieldError) as caught:
        Product.owner["name"]

    assert caught.value.code == "key_on_field"

"""How a plain model becomes a dict: the stored name of a field (alias),
the order of the fields and of the extras, serializers and computed fields
that change nothing, a root model that is its root."""

import decimal
import enum
from typing import Any

import pydantic
import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel

from beanie._odm.utils.encoder import Encoder
from tests.support.encoded import assert_encodes_to, d128

pytestmark = pytest.mark.unit


class Colour(enum.StrEnum):
    RED = "red"


class Priced(BaseModel):
    price: decimal.Decimal
    tag: str = "t"

    @pydantic.field_serializer("price")
    def _bad(self, value: Any) -> str:
        return "BAD"


class Receipt(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field("n", alias="nm")
    inner: Priced = Priced(price=decimal.Decimal("1.5"))
    inners: list[Priced] = [Priced(price=decimal.Decimal(i)) for i in range(3)]
    hidden: int = Field(7, exclude=True)
    maybe: int | None = None
    color: Colour = Colour.RED


class Numbers(RootModel[list[int]]):
    pass


class Holder(BaseModel):
    value: RootModel[list[decimal.Decimal]]


class Hidden(BaseModel):
    shown: int = Field(1, exclude=True)
    explicit: int = Field(2, exclude=False)
    plain: int = 3


class Aliased(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    one: int = Field(1, alias="")
    two: int = Field(2, validation_alias="vb", serialization_alias="sb")
    three: int = Field(3, alias="real", serialization_alias="ignored")


class Fancy(BaseModel):
    first: int = 1

    @pydantic.field_serializer("first")
    def _first(self, value: int) -> str:
        return "BAD"

    @pydantic.model_serializer
    def _all(self) -> dict:
        return {"BAD": True}

    @pydantic.computed_field
    @property
    def extra_value(self) -> int:
        return 9


class Loose(BaseModel):
    model_config = ConfigDict(extra="allow")

    first: int = 1


class Parent(BaseModel):
    first: int = 1
    second: int = 2


class ChildModel(Parent):
    third: int = 3
    first: int = 10


def stored_inner(price: str) -> dict[str, Any]:
    return {"price": d128(price), "tag": "t"}


def stored_receipt(**changes: Any) -> dict[str, Any]:
    """What a Receipt becomes: field order, alias as key, no serializers."""
    expected: dict[str, Any] = {
        "nm": "n",
        "inner": stored_inner("1.5"),
        "inners": [stored_inner("0"), stored_inner("1"), stored_inner("2")],
        "hidden": 7,
        "maybe": None,
        "color": "red",
    }
    expected.update(changes)
    return expected


def test_a_model_uses_aliases_extras_and_ignores_serializers():
    receipt = Receipt(nm="x", extra_one=decimal.Decimal("2"), extra_two=None)
    expected = stored_receipt(nm="x", extra_one=d128("2"), extra_two=None)
    del expected["hidden"]
    assert_encodes_to(receipt, expected)


def test_a_model_nested_in_a_dict_follows_the_same_rules():
    assert_encodes_to(
        {"m": Priced(price=decimal.Decimal("2"))}, {"m": stored_inner("2")}
    )


def test_an_empty_alias_is_the_name_and_other_aliases_are_ignored():
    assert list(Encoder().encode(Aliased())) == ["one", "two", "real"]


def test_serializers_and_computed_fields_change_nothing():
    assert Encoder().encode(Fancy()) == {"first": 1}


def test_a_field_exclude_counts_only_when_it_is_true():
    assert Encoder().encode(Hidden()) == {"explicit": 2, "plain": 3}


def test_extra_fields_come_after_the_fields_in_their_order():
    assert list(Encoder().encode(Loose(z=1, b=2))) == ["first", "z", "b"]


def test_the_fields_of_a_parent_come_first_in_their_order():
    encoded = Encoder().encode(ChildModel())
    assert list(encoded) == ["first", "second", "third"]
    assert encoded["first"] == 10


def test_a_root_model_becomes_its_root():
    assert_encodes_to(Numbers([1, 2]), [1, 2])
    assert_encodes_to({"r": Numbers([3])}, {"r": [3]})
    assert_encodes_to(RootModel[list[str]](["dog", "cat"]), ["dog", "cat"])


def test_a_nested_model_that_has_a_root_model_encodes_its_root():
    holder = Holder(
        value=RootModel[list[decimal.Decimal]]([decimal.Decimal("1")])
    )
    assert_encodes_to(holder, {"value": [d128("1")]})
    assert_encodes_to(RootModel[int](3), 3)

"""Custom encoders by type: the exact type goes first, then the order of the
mapping; an encoder replaces a built-in rule, is not applied to dict keys,
its result is not encoded again, and an error of the caller passes through
unchanged."""

import dataclasses
import datetime
import decimal
import enum
from collections.abc import Callable
from typing import Any

import bson
import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie._odm.utils.encoder import Encoder

pytestmark = pytest.mark.unit


class Colour(enum.StrEnum):
    RED = "red"


class Pair(BaseModel):
    first: int = 1
    second: int = 2


class Priced(BaseModel):
    price: decimal.Decimal
    label: str = "t"


class Receipt(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field("n", alias="nm")
    inner: Priced = Priced(price=decimal.Decimal("1.5"))
    inners: list[Priced] = [Priced(price=decimal.Decimal(i)) for i in range(3)]
    color: Colour = Colour.RED


@dataclasses.dataclass
class Counted:
    count: int


class WholeNumber(int):
    pass


def encode(value: Any, custom: Any = None) -> Any:
    return Encoder(custom_encoders=custom).encode(value)


def test_a_custom_encoder_wins_over_the_default():
    custom: dict[type, Callable[[Any], Any]] = {int: lambda v: f"<{v}>"}
    assert encode([1, "a", {"k": 2}], custom) == ["<1>", "a", {"k": "<2>"}]


def test_a_custom_encoder_wins_over_the_scalar_shortcut():
    assert encode(21, {int: lambda value: value * 2}) == 42


def test_a_custom_encoder_wins_over_the_encoder_of_the_library():
    assert encode(decimal.Decimal("1.5"), {decimal.Decimal: str}) == "1.5"
    assert isinstance(encode(decimal.Decimal("1.5")), bson.Decimal128)


def test_a_custom_encoder_is_used_inside_a_model():
    encoded = encode(Receipt(), {decimal.Decimal: str})
    assert encoded == {
        "nm": "n",
        "inner": {"price": "1.5", "label": "t"},
        "inners": [{"price": str(i), "label": "t"} for i in range(3)],
        "color": "red",
    }


def test_a_custom_encoder_is_used_for_a_datetime():
    assert isinstance(
        encode(datetime.datetime.now(), {datetime.datetime: str}), str
    )


def test_a_custom_encoder_matches_a_base_class():
    assert encode(Colour.RED, {enum.Enum: lambda member: member.name}) == "RED"
    assert encode(True, {int: lambda value: "I"}) == "I"


def test_a_custom_encoder_for_object_sees_the_containers_too():
    custom: dict[type, Callable[[Any], Any]] = {
        object: lambda v: "O",
        int: lambda v: "I",
    }
    assert encode([1, "a"], custom) == "O"


def test_the_exact_type_goes_first_then_the_mapping_order():
    custom = {object: lambda v: "any", int: lambda v: "int"}
    assert encode(5, custom) == "int"
    assert encode(5.0, custom) == "any"
    assert encode(True, custom) == "any"
    custom = {int: lambda v: "int", object: lambda v: "any"}
    assert encode(5, custom) == "int"
    assert encode(5.0, custom) == "any"
    assert encode(True, custom) == "int"


def test_a_subclass_that_is_not_listed_takes_the_first_fitting_entry():
    custom = {object: lambda v: "any", int: lambda v: "int"}
    assert encode(WholeNumber(1), custom) == "any"
    custom = {int: lambda v: "int", object: lambda v: "any"}
    assert encode(WholeNumber(1), custom) == "int"


def test_the_exact_entry_wins_even_when_object_is_listed_first():
    custom = {object: lambda v: "any", str: lambda v: "str"}
    assert encode("a", custom) == "str"


def test_a_custom_encoder_replaces_a_container_a_model_and_is_not_applied_to_keys():
    custom = {
        dict: lambda v: "DICT",
        Pair: lambda v: "PAIR",
        str: lambda v: "S",
    }
    assert encode({"k": 1}, custom) == "DICT"
    assert encode([Pair()], custom) == ["PAIR"]
    assert encode(Pair(), custom) == "PAIR"
    assert encode({1: 1}, {int: lambda v: v + 1}) == {"1": 2}
    assert encode({1: 1}, {int: lambda v: "I"}) == {"1": "I"}


def test_an_empty_mapping_or_none_means_no_custom_encoders():
    assert encode(5, {}) == 5
    assert encode(5, None) == 5


def test_the_result_of_a_custom_encoder_is_not_encoded_again():
    marker = decimal.Decimal("1")
    result = encode(3, {int: lambda v: marker})
    assert type(result) is decimal.Decimal
    assert result == marker


@pytest.mark.parametrize(
    "error", [KeyError("boom"), LookupError("mine")], ids=type
)
def test_an_error_of_a_custom_encoder_passes_through_unchanged(error):
    def broken(value: Any) -> Any:
        raise error

    with pytest.raises(type(error)) as caught:
        encode([1], {int: broken})
    assert str(caught.value) == str(error)


def test_a_custom_encoder_can_call_the_encoder_again():
    def again(value: Counted) -> Any:
        return {"inner": encode([value.count, decimal.Decimal(value.count)])}

    result = encode([Counted(1), Counted(2)], {Counted: again})
    assert result == [
        {"inner": [1, bson.Decimal128("1")]},
        {"inner": [2, bson.Decimal128("2")]},
    ]

"""The native Decimal128 to Decimal conversion equals bson's own
`Decimal128.to_decimal()` in value, sign, digits and exponent."""

import decimal
import random
from typing import Any

import beanie_core
import bson
import pytest
from pydantic import BaseModel

from beanie._odm.custom_types.decimal import DecimalAnnotation

pytestmark = pytest.mark.unit

EDGES = [
    "0",
    "-0",
    "0.00",
    "1",
    "-1",
    "1.50",
    "1.5",
    "123456789.123456789",
    "-0.000001",
    "1E+5",
    "1E-6176",
    "-1E-6176",
    "9" * 34,
    "-" + "9" * 34,
    "1E+6111",
    "9" * 34 + "E+6111",
    "1" + "0" * 33,
    "0E+6111",
    "0E-6176",
    "NaN",
    "-NaN",
    "Infinity",
    "-Infinity",
]


class Holder(BaseModel):
    price: DecimalAnnotation
    prices: list[DecimalAnnotation] = []


def same_decimal(native: decimal.Decimal, expected: decimal.Decimal) -> bool:
    if native.is_nan() or expected.is_nan():
        return native.is_nan() and expected.is_nan()
    return type(native) is type(expected) and (
        native.as_tuple() == expected.as_tuple()
    )


def outcome(convert: Any, value: bson.Decimal128) -> tuple[str, Any]:
    try:
        return "ok", convert(value)
    except (ValueError, ArithmeticError) as error:
        return "error", type(error)


@pytest.mark.parametrize("text", EDGES)
def test_edges_match_bsons_own_conversion(text: str):
    value = bson.Decimal128(decimal.Decimal(text))
    assert same_decimal(
        beanie_core.decimal128_to_decimal(value), value.to_decimal()
    )


def test_random_decimals_match():
    rng = random.Random(183)
    for _ in range(5000):
        digits = "".join(
            rng.choice("0123456789") for _ in range(rng.randint(1, 34))
        )
        sign = rng.choice(["", "-"])
        exponent = rng.randint(-6176, 6111)
        value = bson.Decimal128(decimal.Decimal(f"{sign}{digits}E{exponent}"))
        assert same_decimal(
            beanie_core.decimal128_to_decimal(value), value.to_decimal()
        )


def test_random_raw_bid_bytes_match_even_when_not_canonical():
    # arbitrary 16 bytes: non-canonical coefficients, special forms, NaN
    # payloads. Whatever bson does (a value or an error), the native version
    # does too.
    rng = random.Random(1830)
    for _ in range(5000):
        raw = bytes(rng.getrandbits(8) for _ in range(16))
        value = bson.Decimal128.from_bid(raw)
        native = outcome(beanie_core.decimal128_to_decimal, value)
        expected = outcome(bson.Decimal128.to_decimal, value)
        assert native[0] == expected[0], raw
        if native[0] == "ok":
            assert same_decimal(native[1], expected[1]), raw
        else:
            assert native[1] is expected[1], raw


@pytest.mark.parametrize(
    "value",
    [None, 1, 1.5, "1.5", b"1", decimal.Decimal("2.5"), [1], {"a": 1}],
)
def test_anything_but_a_decimal128_comes_back_unchanged(value: Any):
    assert beanie_core.decimal128_to_decimal(value) is value


def test_the_decimal_annotation_validates_a_decimal128():
    holder = Holder(
        price=bson.Decimal128("1.50"),
        prices=[bson.Decimal128("2"), decimal.Decimal("3.0")],
    )
    assert holder.price.as_tuple() == decimal.Decimal("1.50").as_tuple()
    assert [p.as_tuple() for p in holder.prices] == [
        decimal.Decimal("2").as_tuple(),
        decimal.Decimal("3.0").as_tuple(),
    ]

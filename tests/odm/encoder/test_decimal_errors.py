"""What the encoder writes for a Decimal: the bytes of `bson.Decimal128`,
whatever the written shape is, and a `ModelError` (with bson's error as the
cause, and never the value in the text) for what Decimal128 cannot hold."""

import decimal
from typing import Any

import bson
import pytest

from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import BeanieError, ModelError

pytestmark = pytest.mark.unit

# 46 digits: more than 128 bits, the coefficient wraps to a small number
# when a digit loop does not check the overflow
WRAPS = "9839831549950585033911514496721170968182047600"

# 2**128: 39 digits, the first coefficient that does not fit in 128 bits (the
# multiplication by ten passes, the addition of the last digit overflows)
TWO_POW_128 = "340282366920938463463374607431768211456"

# the ways `str(Decimal)` can look: plain, with a point, scientific, with
# leading and trailing zeros, negative, zero, the limits of 34 digits, and the
# values `bson` decides on its own (NaN, infinity, an exponent out of range)
SHAPES = [
    "0",
    "-0",
    "0.00",
    "-0.0010",
    "00012",
    "7",
    "-7",
    "1.50",
    "123456789.123456789",
    "0.000001",
    "1E+3",
    "-1E-7",
    "1.5E+20",
    "0E+5",
    "0E-6176",
    "1E-6176",
    "1E+6111",
    "9" * 34,
    "1" + "0" * 33,
    "1" + "0" * 34,  # 35 digits: bson moves it to 1.0..0E+34
    "-" + "9" * 34,
    "0." + "0" * 40 + "1",
    "1" + "0" * 33 + "E+6077",
    "1E+6112",
    "NaN",
    "-NaN",
    "Infinity",
    "-Infinity",
]

# values that Decimal128 holds exactly, as the digits and the exponent
KEPT = [
    "0",
    "-0",
    "1",
    "-1",
    "1.50",
    "1E+3",
    "1E+5",
    "123456789.123456789",
    "-0.000001",
    "1E-6176",
    "9" * 34,
    "-" + "9" * 34,
    "1E+6111",
    "9" * 34 + "E+6111",
    "1" + "0" * 33,
    "1.234567890123456789012345678901234",
    "Infinity",
    "-Infinity",
]

REFUSED = [
    "1" * 35,
    "1E-6177",
    "NaN123",
    TWO_POW_128,
    "-" + TWO_POW_128,
    WRAPS,
    "-" + WRAPS,
    WRAPS + "E+5",
    "0." + WRAPS,
]


class ShownAsLetters(decimal.Decimal):
    def __str__(self) -> str:
        return "abc"


class ShownAsBadExponent(decimal.Decimal):
    def __str__(self) -> str:
        return "1Ex"


class ShownAsNothing(decimal.Decimal):
    def __str__(self) -> str:
        return ""


class ShownWithTwoPoints(decimal.Decimal):
    def __str__(self) -> str:
        return "1.2.3"


class OtherNumberText(decimal.Decimal):
    def __str__(self) -> str:
        return "5"


class PlainSubclass(decimal.Decimal):
    pass


def encode(value: Any) -> Any:
    return Encoder().encode(value)


def bid_of(value: decimal.Decimal) -> bytes:
    return encode(value).bid


@pytest.mark.parametrize("text", SHAPES)
def test_the_bytes_are_those_of_bson(text: str):
    value = decimal.Decimal(text)

    assert bid_of(value) == bson.Decimal128(value).bid


@pytest.mark.parametrize("text", KEPT)
def test_a_decimal_keeps_every_digit_and_the_exponent(text: str):
    actual = encode(decimal.Decimal(text))

    assert type(actual) is bson.Decimal128
    assert actual.bid == bson.Decimal128(text).bid


def test_a_decimal_above_the_exponent_range_is_clamped():
    assert (
        encode(decimal.Decimal("1E+6112")).bid
        == bson.Decimal128("1.0E+6112").bid
    )


def test_the_edge_of_the_range_still_encodes():
    assert encode(decimal.Decimal("9" * 34)).to_decimal() == decimal.Decimal(
        "9" * 34
    )
    assert str(encode(decimal.Decimal("1E-6176"))) == "1E-6176"


@pytest.mark.parametrize("text", REFUSED)
def test_what_bson_refuses_is_refused_with_bsons_error_as_cause(text: str):
    value = decimal.Decimal(text)
    with pytest.raises(Exception) as bsons:
        bson.Decimal128(value)

    with pytest.raises(ModelError) as caught:
        bid_of(value)

    assert type(caught.value.__cause__) is type(bsons.value)


@pytest.mark.parametrize(
    "kind",
    [ShownAsLetters, ShownAsBadExponent, ShownAsNothing, ShownWithTwoPoints],
)
def test_a_subclass_that_shows_itself_oddly_still_gets_the_bytes_of_bson(
    kind: type[decimal.Decimal],
):
    assert (
        bid_of(kind("12.50")) == bson.Decimal128(decimal.Decimal("12.50")).bid
    )


def test_a_subclass_with_a_valid_looking_but_different_text_keeps_its_number():
    assert (
        bid_of(OtherNumberText("12.50"))
        == bson.Decimal128(decimal.Decimal("12.50")).bid
    )


@pytest.mark.parametrize("text", [WRAPS, TWO_POW_128])
def test_a_subclass_with_a_coefficient_that_wraps_is_refused_like_bson(
    text: str,
):
    value = PlainSubclass(text)
    with pytest.raises(Exception) as bsons:
        bson.Decimal128(value)

    with pytest.raises(ModelError) as caught:
        bid_of(value)

    assert type(caught.value.__cause__) is type(bsons.value)


def test_a_decimal_with_too_many_digits_is_a_model_error():
    with pytest.raises(ModelError) as raised:
        encode(decimal.Decimal("9" * 35))

    assert isinstance(raised.value, BeanieError)
    assert raised.value.beanie_code == "model"
    assert str(raised.value) == (
        "Cannot encode a Decimal as Decimal128: bson does not take the value "
        "(more than 34 digits, an exponent out of range, a signaling NaN, "
        "or a NaN with a payload)"
    )
    assert isinstance(raised.value.__cause__, decimal.DecimalException)


@pytest.mark.parametrize("text", ["1E-6177", "1E+7000"])
def test_a_decimal_outside_the_exponent_range_is_a_model_error(text: str):
    with pytest.raises(ModelError) as raised:
        encode(decimal.Decimal(text))

    assert isinstance(raised.value.__cause__, decimal.DecimalException)


@pytest.mark.parametrize("text", ["NaN123", "sNaN123", "-NaN7"])
def test_a_nan_with_a_payload_is_a_model_error_in_every_container(text: str):
    value = decimal.Decimal(text)
    for subject in (value, [value], {"k": value}):
        with pytest.raises(ModelError) as caught:
            encode(subject)
        assert isinstance(caught.value.__cause__, ValueError)
        assert "Decimal128" in str(caught.value)
        assert text not in str(caught.value)


@pytest.mark.parametrize(
    "text", ["1" * 35, "1E-6177", "1E+7000", "-" + "9" * 40]
)
def test_the_message_names_the_problem_and_never_the_value(text: str):
    with pytest.raises(ModelError) as caught:
        encode({"a": [decimal.Decimal(text)]})

    assert "Decimal128" in str(caught.value)
    assert text.strip("-") not in str(caught.value)
    assert "  " not in str(caught.value)


def test_the_error_text_of_a_decimal_differs_from_the_one_of_an_unknown_type():
    with pytest.raises(ModelError) as decimal_error:
        encode(decimal.Decimal("NaN123"))
    with pytest.raises(ModelError) as other:
        encode(object())

    assert str(other.value) != str(decimal_error.value)

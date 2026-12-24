"""Oracles for the native encoder that lean only on pymongo's `bson` and on
plain properties, for any value hypothesis builds:

1. Bytes oracle: whatever the native encoder returns, `bson.encode` produces
   exactly the bytes of the same value written the way bson wants it (a
   Decimal becomes Decimal128, the rest is already bson).
2. Round trip: encode, then decode, gives back the original value.
3. Decimal128: the bid of the native Decimal128 equals bson's, and the
   native conversion back to Decimal equals bson's own.
4. The snapshot of an encoded document gives the same document back.

A new value type goes into `leaves()` (one line, plus its bson twin in
`as_bson` if bson cannot take it as is)."""

import datetime
import decimal
from typing import Any

import beanie_core
import bson
import hypothesis
import hypothesis.strategies as st
import pytest
from bson import Decimal128, ObjectId

from beanie._odm.utils.encoder import Encoder

pytestmark = [
    pytest.mark.unit,
    pytest.mark.filterwarnings(
        "ignore:It looks like `register_random` was passed an object:"
        "hypothesis.errors.HypothesisWarning"
    ),
]

given, example = hypothesis.given, hypothesis.example

SETTINGS = hypothesis.settings(
    max_examples=300,
    deadline=None,
    suppress_health_check=[hypothesis.HealthCheck.too_slow],
)

# bson dates have millisecond precision and a naive UTC meaning
DATES = st.datetimes(
    min_value=datetime.datetime(1970, 1, 1),
    max_value=datetime.datetime(2100, 1, 1),
).map(
    lambda value: value.replace(microsecond=value.microsecond // 1000 * 1000)
)

# finite Decimal128 range: 34 digits, exponent -6176..6111
DECIMALS = st.builds(
    lambda sign, digits, exponent: decimal.Decimal(
        (sign, tuple(digits), exponent)
    ),
    st.integers(0, 1),
    st.lists(st.integers(0, 9), min_size=1, max_size=34),
    st.integers(-6176, 6111 - 33),
)


def leaves() -> st.SearchStrategy[Any]:
    return st.one_of(
        st.none(),
        st.booleans(),
        st.integers(-(2**63), 2**63 - 1),
        st.floats(allow_nan=False),
        st.text(st.characters(blacklist_characters="\x00", codec="utf-8")),
        DATES,
        st.binary(min_size=12, max_size=12).map(ObjectId),
        DECIMALS,
    )


KEYS = st.text(
    st.characters(blacklist_characters="\x00", codec="utf-8"),
    min_size=1,
    max_size=8,
)


def values() -> st.SearchStrategy[Any]:
    return st.recursive(
        leaves(),
        lambda inner: st.one_of(
            st.lists(inner, max_size=4),
            st.dictionaries(KEYS, inner, max_size=4),
        ),
        max_leaves=12,
    )


def documents() -> st.SearchStrategy[dict[str, Any]]:
    return st.dictionaries(KEYS, values(), min_size=1, max_size=5)


def as_bson(value: Any) -> Any:
    """The value the way bson wants it: Decimal is Decimal128, the rest is
    already bson."""
    if isinstance(value, decimal.Decimal):
        return Decimal128(value)
    if isinstance(value, dict):
        return {key: as_bson(item) for key, item in value.items()}
    if isinstance(value, list):
        return [as_bson(item) for item in value]
    return value


def encode(value: Any) -> Any:
    return Encoder().encode(value)


@SETTINGS
@given(documents())
@example({"d": decimal.Decimal("0E+6111")})
@example({"d": decimal.Decimal("-0.00")})
@example({"f": -0.0, "i": 2**63 - 1, "s": ""})
def test_encoded_bytes_equal_what_bson_makes_of_the_same_value(document):
    native = encode(document)
    assert bson.encode(native) == bson.encode(as_bson(document))


@SETTINGS
@given(documents())
def test_encode_then_decode_gives_back_the_value(document):
    decoded = bson.decode(bson.encode(encode(document)))
    assert decoded == as_bson(document)


@SETTINGS
@given(DECIMALS)
@example(decimal.Decimal("9" * 34))
@example(decimal.Decimal("1E-6176"))
def test_native_decimal128_has_the_bid_of_bson(value):
    assert encode(value).bid == Decimal128(value).bid


@SETTINGS
@given(DECIMALS)
def test_native_decimal_conversion_equals_bsons(value):
    d128 = Decimal128(value)
    ours = beanie_core.decimal128_to_decimal(d128)
    theirs = d128.to_decimal()
    assert ours.as_tuple() == theirs.as_tuple()


@SETTINGS
@given(documents())
def test_the_snapshot_of_an_encoded_document_gives_the_same_document_back(
    document,
):
    encoded = encode(document)
    snapshot = beanie_core.Snapshot.from_dict(encoded)
    assert snapshot.to_dict() == encoded
    again = beanie_core.Snapshot.from_dict(encoded).to_dict()
    assert bson.encode(again) == bson.encode(encoded)

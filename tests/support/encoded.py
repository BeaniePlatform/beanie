"""Helpers to compare what the encoder gives: values equal in type as well as
in value (`1 == True` and `1 == 1.0` are not the same encoded value), and the
one-line check that a value encodes to what the BSON documentation says."""

from typing import Any

import bson

from beanie._odm.utils.encoder import Encoder


def d128(text: str) -> bson.Decimal128:
    """The `Decimal128` that spells `text`."""
    return bson.Decimal128(text)


def same(left: Any, right: Any) -> bool:
    """Equal values of equal types, all the way down, dict order included."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return list(left) == list(right) and all(
            same(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            same(first, second)
            for first, second in zip(left, right, strict=True)
        )
    return bool(left == right)


def assert_encodes_to(value: Any, expected: Any) -> None:
    """`Encoder().encode(value)` is `expected`, type for type."""
    actual = Encoder().encode(value)
    assert same(actual, expected), f"{actual!r} != {expected!r}"

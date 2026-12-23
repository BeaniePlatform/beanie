"""tests/support/encoded.py: the comparison of encoded values is strict about
types and about the order of a dict."""

import bson
import pytest

from tests.support.encoded import assert_encodes_to, d128, same

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "left, right",
    [(1, True), (1, 1.0), ({"a": 1, "b": 2}, {"b": 2, "a": 1}), ([1], (1,))],
    ids=["int-bool", "int-float", "dict-order", "list-tuple"],
)
def test_values_that_differ_in_type_or_order_are_not_the_same(left, right):
    assert not same(left, right)


def test_equal_values_of_equal_types_are_the_same_all_the_way_down():
    assert same({"a": [1, {"b": "x"}]}, {"a": [1, {"b": "x"}]})


def test_d128_spells_its_text():
    assert d128("1.10") == bson.Decimal128("1.10")
    assert str(d128("1.10")) == "1.10"


def test_assert_encodes_to_refuses_a_wrong_type():
    assert_encodes_to(b"ab", bson.Binary(b"ab", 0))
    with pytest.raises(AssertionError):
        assert_encodes_to(True, 1)

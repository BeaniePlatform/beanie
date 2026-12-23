"""A pipeline nested too deep is refused by `parse_query` with a
`MalformedQueryError` and a hint, never a bare `RecursionError`. The depth of
a stage is 1; each object or list inside it adds 1. A tuple (a Python caller
can pass one) is looked into like a list."""

import json

import pytest

from beanie.exceptions import MalformedQueryError
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit

# a stage may be nested this deep
DEEPEST_STAGE = 100


def nested(levels):
    """`$match` over `levels` objects, so the stage is `levels + 1` deep."""
    text = '{"plan":' * levels + "1" + "}" * levels
    return {
        "collection": "orders",
        "pipeline": [{"$match": json.loads(text)}],
    }


def match_on(value):
    return {"collection": "orders", "pipeline": [{"$match": {"plan": value}}]}


def test_the_deepest_allowed_nesting_is_read():
    query = parse_query(nested(DEEPEST_STAGE - 1))
    assert query.collection == "orders"


def test_one_level_deeper_is_refused_with_a_hint():
    with pytest.raises(MalformedQueryError) as caught:
        parse_query(nested(DEEPEST_STAGE))
    assert str(DEEPEST_STAGE) in str(caught.value)
    assert caught.value.beanie_hint


def test_a_very_deep_nesting_is_refused_not_a_recursion_error():
    with pytest.raises(MalformedQueryError):
        parse_query(nested(5000))


def test_a_deep_list_is_counted_too():
    deep: object = 1
    for _ in range(DEEPEST_STAGE + 5):
        deep = [deep]
    with pytest.raises(MalformedQueryError):
        parse_query(match_on(deep))


def test_a_deep_nesting_inside_a_tuple_is_a_malformed_query():
    value: list = []
    for _ in range(5000):
        value = [value]
    with pytest.raises(MalformedQueryError, match="nested"):
        parse_query(match_on((value,)))


def test_a_tuple_of_small_values_is_read():
    query = parse_query(match_on((1, 2)))
    assert query.collection == "orders"

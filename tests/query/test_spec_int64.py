"""A whole number above the int64 range of BSON is refused where a client's
text is read, with the place named, so the driver never meets it (an
"internal error (OverflowError)"). Here: the query (a stage value, a nested
value, a value inside a tuple, the `limit`). The code reader and the recipe
values have their own files."""

import pytest

from beanie.exceptions import MalformedQueryError
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit

BIGGEST = 2**63 - 1
SMALLEST = -(2**63)
TOO_BIG = 2**63
TOO_SMALL = -(2**63) - 1


def query_of(stage):
    return {"collection": "small", "pipeline": [stage]}


def test_the_biggest_int64_is_read():
    query = parse_query(query_of({"$limit": BIGGEST}))
    assert query.pipeline == [{"$limit": BIGGEST}]


def test_the_smallest_int64_is_read():
    query = parse_query(query_of({"$match": {"balance": SMALLEST}}))
    assert query.pipeline == [{"$match": {"balance": SMALLEST}}]


def test_a_stage_value_above_int64_is_refused_with_the_place():
    with pytest.raises(MalformedQueryError, match=r"pipeline\[0\]"):
        parse_query(query_of({"$limit": TOO_BIG}))


def test_a_nested_value_above_int64_is_refused():
    with pytest.raises(MalformedQueryError, match="int64"):
        parse_query(query_of({"$match": {"balance": {"$in": [1, [TOO_BIG]]}}}))


def test_a_value_below_int64_is_refused():
    with pytest.raises(MalformedQueryError, match="int64"):
        parse_query(query_of({"$match": {"balance": TOO_SMALL}}))


def test_a_tuple_holding_a_number_beyond_int64_is_refused():
    with pytest.raises(MalformedQueryError, match="int64"):
        parse_query(query_of({"$match": {"balance": (2**70,)}}))


def test_a_big_float_is_not_an_int_and_is_read():
    query = parse_query(query_of({"$match": {"balance": 1e300}}))
    assert query.pipeline == [{"$match": {"balance": 1e300}}]


def test_a_bool_is_not_a_big_int():
    query = parse_query(query_of({"$match": {"paid": True}}))
    assert query.pipeline == [{"$match": {"paid": True}}]


def test_the_limit_of_the_query_above_int64_is_refused():
    with pytest.raises(MalformedQueryError, match="limit"):
        parse_query({"collection": "small", "pipeline": [], "limit": TOO_BIG})

"""A comparison of a field with arithmetic of fields, and comparisons joined
with `&`, `|` and `~`, as the code reader sees them (docs/batteries/
admin-data.md "Code instead of a pipeline")."""

import pytest

from beanie.exceptions import QueryError
from beanie.platform.explore._code import read_code

pytestmark = pytest.mark.unit


def test_a_field_against_arithmetic_of_fields():
    query = read_code(
        'frame("orders").filter(col("paid_amount") > col("total") * 0.5)'
    )
    assert query.pipeline == [
        {
            "$match": {
                "$expr": {
                    "$gt": ["$paid_amount", {"$multiply": ["$total", 0.5]}]
                }
            }
        }
    ]


def test_two_such_comparisons_in_one_filter_are_and_ed():
    query = read_code(
        'frame("orders").filter(col("paid_amount") > col("total") * 0.5, '
        'col("paid_amount") < col("total"))'
    )
    assert len(query.pipeline) == 1
    assert len(query.pipeline[0]["$match"]["$and"]) == 2


def test_comparisons_joined_with_and_or_not_operators():
    both = read_code(
        'frame("orders").filter((col("paid_amount") > col("total")) '
        '& (col("discount") < 1))'
    )
    assert both.pipeline == [
        {
            "$match": {
                "$and": [
                    {"$expr": {"$gt": ["$paid_amount", "$total"]}},
                    {"discount": {"$lt": 1}},
                ]
            }
        }
    ]
    either = read_code(
        'frame("orders").filter((col("paid_amount") > 1) '
        '| (col("discount") < 1))'
    )
    assert either.pipeline == [
        {
            "$match": {
                "$or": [
                    {"paid_amount": {"$gt": 1}},
                    {"discount": {"$lt": 1}},
                ]
            }
        }
    ]
    opposite = read_code('frame("orders").filter(~(col("paid_amount") > 1))')
    assert opposite.pipeline == [
        {"$match": {"$nor": [{"paid_amount": {"$gt": 1}}]}}
    ]


def test_a_missing_parenthesis_is_refused_with_the_way_out():
    with pytest.raises(QueryError, match="parentheses"):
        read_code(
            'frame("orders").filter((col("paid_amount") > 1) '
            '& col("discount") < 5)'
        )

"""The code reader reads the smallest and the biggest int64 (a negated
constant too) and refuses the numbers beyond them with a `CodeError`, as
`parse_query` does for the same numbers in a query."""

import pytest

from beanie.exceptions import CodeError
from beanie.platform.explore._code import read_code
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit

BIGGEST = 2**63 - 1
TOO_BIG = 2**63


def test_the_biggest_int64_is_read():
    query = read_code(f'frame("orders").limit({BIGGEST})')
    assert query.pipeline == [{"$limit": BIGGEST}]


def test_a_number_above_int64_is_a_code_error():
    with pytest.raises(CodeError, match="int64"):
        read_code(f'frame("orders").limit({TOO_BIG})')


def test_the_smallest_int64_is_read_as_a_negated_constant():
    query = read_code(
        'frame("orders").filter({"balance": -9223372036854775808})'
    )
    assert query.pipeline == [{"$match": {"balance": -(2**63)}}]


def test_the_two_paths_agree_on_the_smallest_int64():
    from_query = parse_query(
        {
            "collection": "orders",
            "pipeline": [{"$match": {"balance": -(2**63)}}],
        }
    )
    from_code = read_code(
        'frame("orders").filter({"balance": -9223372036854775808})'
    )
    assert from_code.pipeline == from_query.pipeline


def test_one_below_the_smallest_int64_is_refused():
    with pytest.raises(CodeError, match="outside int64"):
        read_code('frame("orders").filter({"balance": -9223372036854775809})')


def test_a_double_negation_that_leaves_int64_is_refused_by_the_reader():
    with pytest.raises(CodeError, match="outside int64"):
        read_code('frame("orders").filter({"balance": --9223372036854775808})')

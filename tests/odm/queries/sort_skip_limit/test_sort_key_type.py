"""One type says what a sort key is: `FindMany.sort`, `AggregationQuery.sort`,
`find_all(sort=)` and the `sort` option of a find are annotated with the same
alias, which lists a field expression, a name, a pair and a list of them, and
has no `None` of its own (`None` is the default of the arguments that have
one)."""

from types import NoneType
from typing import get_args, get_origin, get_type_hints

import pytest

from beanie import Document
from beanie.fields import FieldRef
from beanie.queries import AggregationQuery, FindMany, FindOptions
from tests.support.database import init

pytestmark = pytest.mark.unit


class Product(Document):
    name: str = ""
    price: int = 0


def sort_of_find_many():
    return get_type_hints(FindMany.sort)["args"]


def test_the_four_places_use_one_type_for_a_sort_key():
    key = sort_of_find_many()

    assert get_type_hints(AggregationQuery.sort)["keys"] == key
    assert key | None == get_type_hints(Document.find_all.__func__)["sort"]
    assert key | None == get_type_hints(FindOptions)["sort"]


def test_a_sort_key_has_no_none_of_its_own():
    assert NoneType not in get_args(sort_of_find_many())


def test_a_sort_key_lists_what_the_calls_accept():
    parts = get_args(sort_of_find_many())

    assert str in parts
    assert any(get_origin(part) is FieldRef for part in parts)
    assert any(getattr(part, "__origin__", None) is tuple for part in parts), (
        "a pair"
    )
    assert any(getattr(part, "__origin__", None) is list for part in parts), (
        "a list of keys"
    )


async def test_the_forms_that_the_type_lists_run():
    async with init(Product):
        await Product.insert_many(
            [Product(name="a", price=2), Product(name="b", price=1)]
        )

        by_field = await Product.find_all(sort=-Product.price).to_list()
        by_pair = await Product.find_all(sort=("price", 1)).to_list()
        by_names = await Product.find_all(sort=["price", "-name"]).to_list()

    assert [row.name for row in by_field] == ["a", "b"]
    assert [row.name for row in by_pair] == ["b", "a"]
    assert [row.name for row in by_names] == ["b", "a"]

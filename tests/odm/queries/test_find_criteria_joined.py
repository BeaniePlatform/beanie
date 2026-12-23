"""`&`, `|` and `~` between comparisons: `(a) & (b)` is `And(a, b)`, `(a) |
(b)` is `Or(a, b)` and `~a` is `Nor(a)`. The trap of Python precedence
(`a > 1 & b < 2`) and a chained comparison (`1 < a < 5`) are refused with the
way out (docs/odm/find.md, "Criteria")."""

import operator

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.operators import And, Nor, Or
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    price: int = 0
    stock: int = 0
    sizes: list[int] = []


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def plain(expression):
    """The filter that a query over `expression` sends, with text keys."""
    return Product.find(expression).get_filter_query()


def cheap_enough():
    return Product.price > 1


def in_stock():
    return Product.stock < 5


def named_x():
    return Product.name == "x"


def test_and_is_the_and_operator(database):
    assert plain(cheap_enough() & in_stock()) == plain(
        And(cheap_enough(), in_stock())
    )


def test_or_is_the_or_operator(database):
    assert plain(cheap_enough() | in_stock()) == plain(
        Or(cheap_enough(), in_stock())
    )


def test_not_is_a_nor(database):
    assert plain(~cheap_enough()) == plain(Nor(cheap_enough()))
    assert plain(~cheap_enough()) == {"$nor": [{"price": {"$gt": 1}}]}


def test_a_chain_of_and_is_one_and(database):
    chain = cheap_enough() & in_stock() & named_x()

    assert plain(chain) == plain(And(cheap_enough(), in_stock(), named_x()))
    assert len(plain(chain)["$and"]) == 3


def test_a_chain_of_or_is_one_or(database):
    chain = cheap_enough() | in_stock() | named_x()

    assert len(plain(chain)["$or"]) == 3


def test_and_inside_or_keeps_its_group(database):
    assert plain(cheap_enough() | (in_stock() & named_x())) == plain(
        Or(cheap_enough(), And(in_stock(), named_x()))
    )


def test_not_of_a_group(database):
    assert plain(~(cheap_enough() & in_stock()))["$nor"][0] == plain(
        And(cheap_enough(), in_stock())
    )


def test_a_filter_dictionary_can_be_joined(database):
    assert plain(cheap_enough() & {"name": "x"})["$and"][1] == {"name": "x"}


def test_a_comparison_of_expressions_can_be_joined(database):
    joined = cheap_enough() & (agg.Size(Product.sizes) > 2)

    assert "$expr" in str(plain(joined))


def test_find_takes_the_joined_comparison(database):
    query = Product.find(cheap_enough() & in_stock())

    assert query.get_filter_query() == plain(And(cheap_enough(), in_stock()))


@pytest.mark.parametrize("join", [operator.and_, operator.or_])
def test_a_missing_parenthesis_is_refused_with_the_way_out(database, join):
    with pytest.raises(QueryError, match="parentheses"):
        join(cheap_enough(), Product.stock)


async def test_joined_comparisons_return_the_right_rows(database):
    await Product.insert_many(
        [
            Product(name="x", price=2, stock=3),
            Product(name="y", price=2, stock=9),
            Product(name="z", price=0, stock=3),
        ]
    )

    both = await Product.find(cheap_enough() & in_stock()).to_list()
    either = await Product.find(cheap_enough() | in_stock()).to_list()
    neither = await Product.find(~cheap_enough()).to_list()

    assert sorted(row.name for row in both) == ["x"]
    assert sorted(row.name for row in either) == ["x", "y", "z"]
    assert sorted(row.name for row in neither) == ["z"]


def test_a_chained_comparison_is_refused_with_a_hint(database):
    with pytest.raises(QueryError) as caught:
        bool(1 < Product.price < 5)

    assert "And(" in caught.value.beanie_hint


def test_a_chained_comparison_of_a_larger_side_is_refused_too(database):
    with pytest.raises(QueryError):
        bool(5 > Product.price > 1)


def test_the_written_out_form_still_works(database):
    query = And(Product.price > 1, Product.price < 5)

    assert plain(query) == {
        "$and": [{"price": {"$gt": 1}}, {"price": {"$lt": 5}}]
    }

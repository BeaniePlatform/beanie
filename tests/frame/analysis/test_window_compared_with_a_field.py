"""A field compared with a window value (`Order.total > agg.Sum(...).over(...)`)
is a comparison of columns: the window value is lifted into a temporary column
when a Frame filters on it (docs/frame/recipes.md "The share of each order in
the total", docs/frame/errors.md "Windows")."""

import pytest

from beanie import Document, agg
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def window():
    return agg.Sum(Product.price).over(window="all")


@pytest.mark.parametrize(
    "build",
    [
        lambda w: Product.price > w,
        lambda w: Product.price >= w,
        lambda w: Product.price < w,
        lambda w: Product.price <= w,
        lambda w: Product.price == w,
        lambda w: Product.price != w,
    ],
)
def test_a_field_compared_with_a_window_value_is_a_comparison_of_columns(
    database,
    build,
):
    comparison = build(window())
    assert "$expr" in comparison.query


@pytest.mark.parametrize(
    "build",
    [
        lambda w: w < Product.price,
        lambda w: w > Product.price,
    ],
)
def test_a_window_value_on_the_left_is_an_expression(database, build):
    # the window value has the operators of an expression
    assert isinstance(build(window()), agg.AggExpr)


def test_a_field_compared_with_a_plain_value_still_works(database):
    assert (Product.price > 5).query == {"price": {"$gt": 5}}

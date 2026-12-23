"""Metrics on nested objects and arrays (docs/frame/analysis.md "Metrics on
nested objects and arrays"): a group by a field inside an object, a sum over
the elements of an array after `explode`, the size of an array as a column and
a filter, and a metric on one group with `When`."""

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from tests.support.database import init

pytestmark = pytest.mark.feature


class BuyerPart(BaseModel):
    country: str
    tier: str


class OrderLinePart(BaseModel):
    sku: str
    qty: int
    price: float


class Order(Document):
    customer: BuyerPart
    items: list[OrderLinePart]


@pytest.fixture
async def database():
    async with init(Order) as database:
        yield database


@pytest.fixture
async def orders(database):
    def order(country, tier, *lines):
        return Order(
            customer=BuyerPart(country=country, tier=tier),
            items=[OrderLinePart(sku=s, qty=q, price=p) for s, q, p in lines],
        )

    await Order.insert_many(
        [
            order("DE", "gold", ("a", 1, 10.0), ("b", 2, 5.0)),
            order("DE", "basic", ("a", 3, 10.0)),
            order("FR", "gold", ("a", 1, 10.0), ("b", 1, 5.0), ("c", 4, 1.0)),
            order("FR", "basic"),
        ]
    )


async def test_a_metric_on_a_nested_object(orders):
    rows = await (
        Order.find()
        .frame()
        .group_by(Order.customer.country)
        .agg(n=agg.Count())
        .sort("country")
        .to_list()
    )
    assert rows == [
        {"country": "DE", "n": 2},
        {"country": "FR", "n": 2},
    ]


async def test_a_metric_on_an_array_of_objects(orders):
    rows = await (
        Order.find()
        .frame()
        .explode(Order.items)
        .group_by(Order.items.sku)
        .agg(qty=agg.Sum(Order.items.qty))
        .sort("sku")
        .to_list()
    )
    assert [(r["sku"], r["qty"]) for r in rows] == [
        ("a", 5),
        ("b", 3),
        ("c", 4),
    ]


async def test_the_size_of_an_array_as_a_column_and_a_filter(orders):
    frame = (
        Order.find()
        .frame()
        .with_columns(lines=agg.Size(Order.items))
        .filter(agg.Size(Order.items) > 1)
    )
    rows = await frame.to_list()
    assert sorted(r["lines"] for r in rows) == [2, 3]


async def test_a_metric_on_one_group_with_when(orders):
    rows = await (
        Order.find()
        .frame()
        .group_by(Order.customer.country)
        .agg(
            gold=agg.Sum(agg.When(Order.customer.tier == "gold", 1, 0)),
            units=agg.Sum(agg.ArraySum(Order.items.qty)),
        )
        .sort("country")
        .to_list()
    )
    assert [(r["country"], r["gold"], r["units"]) for r in rows] == [
        ("DE", 1, 6),
        ("FR", 1, 6),
    ]

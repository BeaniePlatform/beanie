"""The key columns come first in a grouped row, as in a DataFrame
(docs/frame/group.md "Group", "Group by several fields"): group keys, a
keyword key, a group without keys, a time bucket, `top` and the two forms of
`bucket`."""

import datetime

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float


class BuyerPart(BaseModel):
    country: str
    tier: str


class Order(Document):
    customer: BuyerPart
    placed: datetime.datetime | None = None


@pytest.fixture
async def database():
    async with init(Product, Order) as database:
        yield database


async def products():
    await Product(name="Ham", category="meat", price=5.0).insert()
    await Product(name="Steak", category="meat", price=9.0).insert()
    await Product(name="Milk", category="dairy", price=1.5).insert()


def frame():
    return Product.find().frame()


async def test_group_by_puts_the_key_first(database):
    await products()
    rows = await (
        frame()
        .group_by("category")
        .agg(n=agg.Count(), total=agg.Sum(Product.price))
        .sort("category")
        .to_list()
    )
    assert list(rows[0]) == ["category", "n", "total"]


async def test_two_keys_come_first_in_the_given_order(database):
    await products()
    rows = await (
        frame().group_by("category", "name").agg(n=agg.Count()).to_list()
    )
    assert list(rows[0]) == ["category", "name", "n"]


async def test_a_keyword_key_comes_first(database):
    await products()
    rows = await frame().group_by(kind="category").agg(n=agg.Count()).to_list()
    assert list(rows[0]) == ["kind", "n"]


async def test_a_group_without_keys_has_only_the_results(database):
    await products()
    rows = await (
        frame()
        .group_by()
        .agg(n=agg.Count(), total=agg.Sum(Product.price))
        .to_list()
    )
    assert list(rows[0]) == ["n", "total"]


async def test_a_post_step_column_keeps_its_place(database):
    await products()
    rows = await (
        frame()
        .group_by("category")
        .agg(
            names=agg.CountDistinct(Product.name),
            n=agg.Count(),
        )
        .to_list()
    )
    assert list(rows[0]) == ["category", "names", "n"]


async def test_time_bucket_puts_the_bucket_first(database):
    await Order(
        customer=BuyerPart(country="DE", tier="a"),
        placed=datetime.datetime(2026, 1, 2, 3, 4, 5),
    ).insert()
    rows = await (
        Order.find()
        .frame()
        .time_bucket("placed", "day", as_="day")
        .agg(n=agg.Count())
        .to_list()
    )
    assert list(rows[0]) == ["day", "n"]


async def test_top_puts_the_key_first(database):
    await products()
    rows = await frame().top("category", as_="times").to_list()
    assert list(rows[0]) == ["category", "times"]


async def test_bucket_columns_are_in_order(database):
    await products()
    rows = await (
        frame()
        .bucket(Product.price, auto=2)
        .agg(n=agg.Count(), total=agg.Sum(Product.price))
        .to_list()
    )
    assert list(rows[0]) == ["bucket_min", "bucket_max", "n", "total"]
    fixed = await (
        frame()
        .bucket(Product.price, boundaries=[0, 100])
        .agg(n=agg.Count())
        .to_list()
    )
    assert list(fixed[0]) == ["bucket", "n"]

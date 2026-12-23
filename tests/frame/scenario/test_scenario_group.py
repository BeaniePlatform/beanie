"""docs/frame/group.md: the listings of the page with the rows the page prints,
the keys of a group and the steps after a group."""

import datetime

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Product(Document):
    name: str
    category: str
    price: float
    qty: int = 0


class BuyerPart(BaseModel):
    country: str


class OrderLinePart(BaseModel):
    sku: str


class Order(Document):
    placed: datetime.datetime
    customer: BuyerPart
    items: list[OrderLinePart] = []


@pytest.fixture
async def database():
    async with init(Product, Order) as database:
        yield database


@pytest.fixture
async def stock(database):
    for name, category, price, qty in [
        ("Tony's", "choc", 5.0, 10),
        ("Milka", "choc", 3.0, 0),
        ("Cola", "drink", 2.0, 50),
        ("Ham", "meat", 15.0, 4),
        ("Steak", "meat", 25.0, 2),
    ]:
        await Product(
            name=name, category=category, price=price, qty=qty
        ).insert()


@pytest.mark.usefixtures("stock")
async def test_the_first_listing_gives_one_row_per_category_with_the_keys_first():
    """docs/frame/group.md "Group"."""
    rows = await (
        Product.find()
        .frame()
        .group_by(Product.category)
        .agg(
            total=agg.Sum(Product.price),
            n=agg.Count(),
            avg=agg.Avg(Product.price),
            lowest=agg.Min(Product.price),
            highest=agg.Max(Product.price),
        )
        .sort("category")
        .to_list()
    )
    assert rows == [
        {
            "category": "choc",
            "total": 8.0,
            "n": 2,
            "avg": 4.0,
            "lowest": 3.0,
            "highest": 5.0,
        },
        {
            "category": "drink",
            "total": 2.0,
            "n": 1,
            "avg": 2.0,
            "lowest": 2.0,
            "highest": 2.0,
        },
        {
            "category": "meat",
            "total": 40.0,
            "n": 2,
            "avg": 20.0,
            "lowest": 15.0,
            "highest": 25.0,
        },
    ]
    assert list(rows[0]) == [
        "category",
        "total",
        "n",
        "avg",
        "lowest",
        "highest",
    ]


@pytest.mark.usefixtures("stock")
async def test_a_group_by_several_fields_makes_a_group_of_each_combination():
    """docs/frame/group.md "Group by several fields"."""
    rows = await (
        Product.find()
        .frame()
        .group_by("category", "qty")
        .agg(n=agg.Count())
        .sort("-qty", "category")
        .limit(3)
        .to_list()
    )
    assert rows == [
        {"category": "drink", "qty": 50, "n": 1},
        {"category": "choc", "qty": 10, "n": 1},
        {"category": "meat", "qty": 4, "n": 1},
    ]


@pytest.fixture
async def orders(database):
    for year, country, lines in [
        (2025, "DE", ["a", "b"]),
        (2025, "DE", ["a"]),
        (2025, "NL", ["c"]),
        (2026, "DE", ["b", "c"]),
    ]:
        await Order(
            placed=datetime.datetime(year, 6, 1),
            customer=BuyerPart(country=country),
            items=[OrderLinePart(sku=sku) for sku in lines],
        ).insert()


@pytest.mark.usefixtures("orders")
async def test_a_key_can_be_an_expression_with_a_name():
    """docs/frame/group.md "Group by several fields"."""
    rows = await (
        Order.find()
        .frame()
        .group_by(year=agg.Year(Order.placed), country=Order.customer.country)
        .agg(n=agg.Count())
        .sort("year", "country")
        .to_list()
    )
    assert rows == [
        {"year": 2025, "country": "DE", "n": 2},
        {"year": 2025, "country": "NL", "n": 1},
        {"year": 2026, "country": "DE", "n": 1},
    ]


@pytest.mark.usefixtures("orders")
async def test_a_key_given_as_a_field_is_named_by_the_last_segment_of_its_path():
    """docs/frame/group.md "Group by several fields"."""
    by_path = await (
        Order.find()
        .frame()
        .explode(Order.items)
        .group_by(Order.items.sku, Order.customer.country)
        .agg(n=agg.Count())
        .sort("sku", "country")
        .to_list()
    )
    assert by_path == [
        {"sku": "a", "country": "DE", "n": 2},
        {"sku": "b", "country": "DE", "n": 2},
        {"sku": "c", "country": "DE", "n": 1},
        {"sku": "c", "country": "NL", "n": 1},
    ]
    by_keyword = await (
        Order.find()
        .frame()
        .explode(Order.items)
        .group_by(item=Order.items.sku)
        .agg(n=agg.Count())
        .sort("item")
        .to_list()
    )
    assert by_keyword == [
        {"item": "a", "n": 2},
        {"item": "b", "n": 2},
        {"item": "c", "n": 2},
    ]


@pytest.mark.usefixtures("orders")
def test_two_keys_with_one_name_raise_a_query_error_that_is_a_value_error():
    """docs/frame/group.md "Group by several fields"."""
    with pytest.raises(QueryError) as caught:
        Order.find().frame().group_by(
            Order.items.sku, sku=Order.customer.country
        )
    assert isinstance(caught.value, ValueError)
    assert "two keys would be named 'sku'" in str(caught.value)


@pytest.mark.usefixtures("stock")
async def test_first_and_last_follow_the_sort_before_the_group():
    """docs/frame/group.md "Accumulators"."""
    rows = await (
        Product.find()
        .frame()
        .sort("name")
        .group_by(Product.category)
        .agg(
            first=agg.First(Product.name),
            last=agg.Last(Product.name),
            names=agg.Push(Product.name),
            prices=agg.AddToSet(Product.price),
        )
        .sort("category")
        .to_list()
    )
    choc = rows[0]
    assert choc["category"] == "choc"
    assert choc["first"] == "Milka"
    assert choc["last"] == "Tony's"
    assert choc["names"] == ["Milka", "Tony's"]
    assert sorted(choc["prices"]) == [3.0, 5.0]


@pytest.mark.usefixtures("stock")
async def test_a_filter_after_a_group_filters_the_groups_and_a_sort_orders_them():
    """docs/frame/group.md "After a group"."""
    rows = await (
        Product.find()
        .frame()
        .group_by("category")
        .agg(total=agg.Sum("price"))
        .filter({"total": {"$gt": 10}})
        .sort("-total")
        .to_list()
    )
    assert rows == [{"category": "meat", "total": 40.0}]

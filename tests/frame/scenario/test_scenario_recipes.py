"""docs/frame/recipes.md: every recipe of the page, run on the data the page
describes, with the results the page prints."""

import datetime

import pytest
from pymongo.errors import OperationFailure

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from tests.support.database import init, require_server_version

pytestmark = pytest.mark.scenario


class Customer(Document):
    name: str
    country: str


class Product(Document):
    name: str
    category: str
    price: float


class Order(Document):
    customer_id: PydanticObjectId
    placed: datetime.datetime
    total: float
    status: str


class Quote(Document):
    ticker: str
    price: float
    volume: int


def march(day):
    return datetime.datetime(2026, 3, day)


@pytest.fixture
async def database():
    async with init(Customer, Product, Order, Quote) as database:
        yield database


@pytest.fixture
async def shop(database):
    customers = {}
    for name, country in [
        ("Ann", "NL"),
        ("Bob", "NL"),
        ("Eva", "DE"),
        ("Tom", "DE"),
    ]:
        customer = await Customer(name=name, country=country).insert()
        customers[name] = customer.id
    for name, category, price in [
        ("mocha", "coffee", 5.0),
        ("latte", "coffee", 4.5),
        ("espresso", "coffee", 3.0),
        ("matcha", "tea", 6.0),
        ("sencha", "tea", 3.5),
        ("chai", "tea", 3.0),
        ("oolong", "tea", 2.5),
    ]:
        await Product(name=name, category=category, price=price).insert()
    for who, day, total, status in [
        ("Ann", 1, 20.0, "paid"),
        ("Ann", 2, 35.0, "paid"),
        ("Ann", 5, 50.0, "paid"),
        ("Ann", 9, 30.0, "paid"),
        ("Bob", 2, 10.0, "cancelled"),
        ("Bob", 6, 25.0, "paid"),
        ("Eva", 5, 15.0, "paid"),
        ("Eva", 9, 40.0, "paid"),
    ]:
        await Order(
            customer_id=customers[who],
            placed=march(day),
            total=total,
            status=status,
        ).insert()
    return customers


def daily_revenue():
    return (
        Order.find()
        .frame()
        .time_bucket(Order.placed, "day")
        .agg(revenue=agg.Sum(Order.total))
    )


@pytest.mark.usefixtures("shop")
async def test_the_two_most_expensive_products_of_each_category():
    """docs/frame/recipes.md "The two most expensive products of each category"."""
    rows = await (
        Product.find()
        .frame()
        .with_columns(
            place=agg.Rank().over(partition_by=Product.category, sort="-price")
        )
        .filter({"place": {"$lte": 2}})
        .sort("category", "place")
        .select("category", "name", "price", "place")
        .to_list()
    )
    assert [
        (row["category"], row["name"], row["price"], row["place"])
        for row in rows
    ] == [
        ("coffee", "mocha", 5.0, 1),
        ("coffee", "latte", 4.5, 2),
        ("tea", "matcha", 6.0, 1),
        ("tea", "sencha", 3.5, 2),
    ]


@pytest.mark.usefixtures("shop")
async def test_a_tie_gives_more_than_two_rows_with_rank_and_two_with_row_number():
    """docs/frame/recipes.md "The two most expensive products of each category"."""
    await Product(name="cortado", category="coffee", price=4.5).insert()

    def top_two(place):
        return (
            Product.find()
            .frame()
            .with_columns(
                place=place.over(partition_by=Product.category, sort="-price")
            )
            .filter({"place": {"$lte": 2}})
            .filter(Product.category == "coffee")
            .to_list()
        )

    assert len(await top_two(agg.Rank())) == 3
    assert len(await top_two(agg.RowNumber())) == 2


@pytest.mark.usefixtures("shop")
async def test_the_share_of_each_order_in_the_total_in_one_step():
    """docs/frame/recipes.md "The share of each order in the total"."""
    rows = await (
        Order.find()
        .frame()
        .with_columns(
            share=Order.total / agg.Sum(Order.total).over(window="all")
        )
        .select("total", "share")
        .to_list()
    )
    shares = {row["total"]: row["share"] for row in rows}
    assert shares[20.0] == pytest.approx(20 / 225)
    assert shares[35.0] == pytest.approx(35 / 225)
    assert sum(shares.values()) == pytest.approx(1.0)


@pytest.mark.usefixtures("shop")
async def test_the_share_through_a_column_gives_the_same_shares():
    """docs/frame/recipes.md "The share of each order in the total"."""
    rows = await (
        Order.find()
        .frame()
        .with_columns(all=agg.Sum(Order.total).over(window="all"))
        .with_columns(share=Order.total / agg.Col("all"))
        .select("total", "share")
        .to_list()
    )
    shares = {row["total"]: row["share"] for row in rows}
    assert shares[20.0] == pytest.approx(20 / 225)
    assert sum(shares.values()) == pytest.approx(1.0)


@pytest.mark.usefixtures("shop")
async def test_the_revenue_for_each_month():
    """docs/frame/recipes.md "Revenue for each month"."""
    rows = await (
        Order.find()
        .frame()
        .time_bucket(Order.placed, "month")
        .agg(revenue=agg.Sum(Order.total), n=agg.Count())
        .sort("bucket")
        .to_list()
    )
    assert rows == [{"bucket": march(1), "revenue": 225.0, "n": 8}]


@pytest.mark.usefixtures("shop")
async def test_a_running_total_for_each_customer():
    """docs/frame/recipes.md "A running total for each customer"."""
    rows = await (
        Order.find()
        .frame()
        .with_columns(
            running=agg.Sum(Order.total).over(
                partition_by=Order.customer_id,
                sort=Order.placed,
                window="running",
            )
        )
        .sort("customer_id", "placed")
        .select("customer_id", "total", "running")
        .to_list()
    )
    running = {}
    for row in rows:
        running.setdefault(row["customer_id"], []).append(
            (row["total"], row["running"])
        )
    assert sorted(running.values()) == [
        [(10.0, 10.0), (25.0, 35.0)],
        [(15.0, 15.0), (40.0, 55.0)],
        [(20.0, 20.0), (35.0, 55.0), (50.0, 105.0), (30.0, 135.0)],
    ]


async def test_the_change_from_the_previous_order_of_the_same_customer(shop):
    """docs/frame/recipes.md "The change from the previous order of the same customer"."""
    rows = await (
        Order.find()
        .frame()
        .with_columns(
            prev=agg.Shift(Order.total, -1).over(
                partition_by=Order.customer_id, sort=Order.placed
            )
        )
        .with_columns(change=Order.total - agg.Col("prev"))
        .filter(Order.customer_id == shop["Ann"])
        .sort("placed")
        .select("total", "prev", "change")
        .to_list()
    )
    assert [(row["total"], row["prev"], row["change"]) for row in rows] == [
        (20.0, None, None),
        (35.0, 20.0, 15.0),
        (50.0, 35.0, 15.0),
        (30.0, 50.0, -20.0),
    ]


@pytest.mark.usefixtures("shop")
async def test_a_daily_series_without_gaps_has_a_zero_on_the_empty_days():
    """docs/frame/recipes.md "A daily series without gaps"."""
    without = await daily_revenue().sort("bucket").to_list()
    assert [row["bucket"].day for row in without] == [1, 2, 5, 6, 9]
    rows = await (
        daily_revenue()
        .densify("bucket", step=1, unit="day")
        .fill_null(revenue=0)
        .sort("bucket")
        .to_list()
    )
    assert [(row["bucket"].day, row["revenue"]) for row in rows] == [
        (1, 20.0),
        (2, 45.0),
        (3, 0),
        (4, 0),
        (5, 65.0),
        (6, 25.0),
        (7, 0),
        (8, 0),
        (9, 70.0),
    ]


@pytest.mark.usefixtures("shop")
async def test_a_moving_average_over_the_last_three_days():
    """docs/frame/recipes.md "A moving average over the last 3 days"."""
    rows = await (
        daily_revenue()
        .densify("bucket", step=1, unit="day")
        .fill_null(revenue=0)
        .with_columns(
            avg3=agg.Avg("revenue").over(
                sort="bucket", window=agg.Range(-2, 0, unit="day")
            )
        )
        .sort("bucket")
        .to_list()
    )
    assert [(row["bucket"].day, round(row["avg3"], 2)) for row in rows][
        :5
    ] == [
        (1, 20.0),
        (2, 32.5),
        (3, 21.67),
        (4, 15.0),
        (5, 21.67),
    ]


@pytest.mark.usefixtures("shop")
async def test_a_smoothed_daily_series_with_an_exponential_average():
    """docs/frame/recipes.md "A smoothed daily series"."""
    rows = await (
        daily_revenue()
        .with_columns(
            ema=agg.ExpMovingAvg("revenue", alpha=0.5).over(sort="bucket")
        )
        .sort("bucket")
        .to_list()
    )
    assert [row["revenue"] for row in rows] == [20.0, 45.0, 65.0, 25.0, 70.0]
    assert [row["ema"] for row in rows] == pytest.approx(
        [20.0, 32.5, 48.75, 36.875, 53.4375]
    )


@pytest.mark.usefixtures("shop")
async def test_the_customers_who_never_ordered():
    """docs/frame/recipes.md "Customers who never ordered"."""
    rows = await (
        Customer.find()
        .frame()
        .lookup(Order, left_on="_id", right_on="customer_id", as_="orders")
        .filter({"orders": {"$size": 0}})
        .select("name", "country")
        .to_list()
    )
    assert [(row["name"], row["country"]) for row in rows] == [("Tom", "DE")]


@pytest.mark.usefixtures("shop")
async def test_the_customers_and_the_revenue_of_each_country():
    """docs/frame/recipes.md "Customers and revenue for each country"."""
    rows = await (
        Order.find()
        .frame()
        .join(Customer, left_on="customer_id", right_on="_id", as_="c")
        .group_by("c.country")
        .agg(
            customers=agg.CountDistinct("customer_id"),
            revenue=agg.Sum(Order.total),
        )
        .sort("country")
        .to_list()
    )
    assert rows == [
        {"country": "DE", "customers": 1, "revenue": 55.0},
        {"country": "NL", "customers": 2, "revenue": 170.0},
    ]


def pivoted_by_status():
    return (
        Order.find()
        .frame()
        .join(Customer, left_on="customer_id", right_on="_id", as_="c")
        .pivot(index="c.country", on="status", value=agg.Sum(Order.total))
    )


@pytest.mark.usefixtures("shop")
async def test_revenue_by_country_and_status_as_a_table():
    """docs/frame/recipes.md "Revenue by country and status, as a table"."""
    frame = pivoted_by_status()
    rows = sorted(await frame.to_list(), key=lambda row: row["country"])
    assert rows == [
        {"country": "DE", "paid": 55.0},
        {"country": "NL", "paid": 160.0, "cancelled": 10.0},
    ]


@pytest.mark.usefixtures("shop")
async def test_a_combination_with_no_orders_is_a_missing_field_and_fill_null_makes_zero():
    """docs/frame/recipes.md "Revenue by country and status, as a table"."""
    frame = pivoted_by_status()
    germany = [row for row in await frame.to_list() if row["country"] == "DE"]
    assert "cancelled" not in germany[0]
    filled = await frame.fill_null(cancelled=0).to_list()
    assert {row["country"]: row["cancelled"] for row in filled} == {
        "DE": 0,
        "NL": 10.0,
    }


@pytest.mark.usefixtures("shop")
async def test_a_pivot_whose_values_give_one_column_name_twice_is_refused_before_the_read():
    """docs/frame/recipes.md "Revenue by country and status, as a table"."""
    await Product(name="category", category="tea", price=1.0).insert()
    frame = (
        Product.find()
        .frame()
        .pivot(index="category", on="name", value=agg.Sum(Product.price))
    )
    with pytest.raises(QueryError, match="category"):
        await frame.to_list()


@pytest.mark.usefixtures("shop")
async def test_the_last_order_of_each_customer():
    """docs/frame/recipes.md "The last order of each customer"."""
    rows = await (
        Order.find()
        .frame()
        .sort("-placed")
        .group_by("customer_id")
        .agg(last=agg.First(Order.placed), total=agg.First(Order.total))
        .to_list()
    )
    assert sorted((row["last"].day, row["total"]) for row in rows) == [
        (6, 25.0),
        (9, 30.0),
        (9, 40.0),
    ]


@pytest.mark.usefixtures("shop")
async def test_the_best_customers():
    """docs/frame/recipes.md "The best customers"."""
    rows = await (
        Order.find()
        .frame()
        .filter(Order.status == "paid")
        .group_by("customer_id")
        .agg(revenue=agg.Sum(Order.total), n=agg.Count())
        .sort("-revenue")
        .limit(2)
        .to_list()
    )
    assert [(row["revenue"], row["n"]) for row in rows] == [
        (135.0, 4),
        (55.0, 2),
    ]


@pytest.mark.usefixtures("shop")
async def test_orders_by_size_fall_into_the_range_that_starts_at_or_below_them():
    """docs/frame/recipes.md "Orders by size"."""
    rows = await (
        Order.find()
        .frame()
        .bucket(Order.total, boundaries=[0, 20, 40, 100])
        .agg(n=agg.Count())
        .sort("bucket")
        .to_list()
    )
    assert rows == [
        {"bucket": 0, "n": 2},
        {"bucket": 20, "n": 4},
        {"bucket": 40, "n": 2},
    ]


@pytest.mark.usefixtures("shop")
async def test_an_order_outside_the_boundaries_fails_on_the_server_and_a_default_catches_it():
    """docs/frame/recipes.md "Orders by size"."""
    narrow = Order.find().frame().bucket(Order.total, boundaries=[0, 20, 40])
    with pytest.raises(OperationFailure):
        await narrow.agg(n=agg.Count()).to_list()
    rows = await (
        Order.find()
        .frame()
        .bucket(Order.total, boundaries=[0, 20, 40], default="other")
        .agg(n=agg.Count())
        .to_list()
    )
    assert {row["bucket"]: row["n"] for row in rows} == {
        0: 2,
        20: 4,
        "other": 2,
    }


@pytest.mark.usefixtures("shop")
async def test_the_median_order():
    """docs/frame/recipes.md "The median order"."""
    median = await (
        Order.find()
        .frame()
        .group_by()
        .agg(median=agg.Median(Order.total))
        .value()
    )
    assert median == 27.5


@pytest.mark.usefixtures("shop")
async def test_the_approximate_median_answers_one_of_the_values(database):
    """docs/frame/recipes.md "The median order"."""
    await require_server_version(database.client, (7, 0))
    median = await (
        Order.find()
        .frame()
        .group_by()
        .agg(median=agg.Median(Order.total, approximate=True))
        .value()
    )
    assert median in {10.0, 15.0, 20.0, 25.0, 30.0, 35.0, 40.0, 50.0}


@pytest.mark.usefixtures("shop")
async def test_the_correlation_of_two_columns_for_each_ticker():
    """docs/frame/recipes.md "Do two columns move together"."""
    for ticker, volumes in [("A", [1, 1, 5, 11, 10]), ("B", [11, 8, 6, 3, 1])]:
        for price, volume in zip(
            [1.0, 2.0, 3.0, 4.0, 5.0], volumes, strict=True
        ):
            await Quote(ticker=ticker, price=price, volume=volume).insert()
    rows = await (
        Quote.find()
        .frame()
        .group_by("ticker")
        .agg(r=agg.Corr(Quote.price, Quote.volume))
        .sort("ticker")
        .to_list()
    )
    assert [(row["ticker"], round(row["r"], 3)) for row in rows] == [
        ("A", 0.927),
        ("B", -0.998),
    ]


@pytest.mark.usefixtures("shop")
async def test_a_correlation_is_null_for_a_constant_column_and_for_one_pair():
    """docs/frame/recipes.md "Do two columns move together"."""
    for price, volume in [(1.0, 5), (2.0, 5), (3.0, 5)]:
        await Quote(ticker="constant", price=price, volume=volume).insert()
    await Quote(ticker="single", price=1.0, volume=1).insert()
    rows = await (
        Quote.find()
        .frame()
        .group_by("ticker")
        .agg(r=agg.Corr(Quote.price, Quote.volume))
        .to_list()
    )
    assert {row["ticker"]: row["r"] for row in rows} == {
        "constant": None,
        "single": None,
    }


@pytest.mark.usefixtures("shop")
async def test_the_result_goes_to_pandas():
    """docs/frame/recipes.md "Hand the result to pandas"."""
    pytest.importorskip("pandas")
    table = await (
        Order.find()
        .frame()
        .group_by("status")
        .agg(n=agg.Count())
        .sort("status")
        .to_pandas()
    )
    assert table.to_dict("list") == {
        "status": ["cancelled", "paid"],
        "n": [1, 7],
    }

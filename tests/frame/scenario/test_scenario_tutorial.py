"""docs/frame/tutorial.md: the code of the page, step by step, with the results
the page shows. A step that stops giving the printed result is a wrong page:
change the page together with the code."""

import datetime

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Customer(Document):
    name: str
    country: str


class Order(Document):
    customer_id: PydanticObjectId
    placed: datetime.datetime
    total: float
    status: str


@pytest.fixture
async def shop():
    async with init(Customer, Order) as database:
        customers = {}
        for name, country in [
            ("Ann", "NL"),
            ("Bob", "NL"),
            ("Eva", "DE"),
            ("Tom", "DE"),
        ]:
            customer = await Customer(name=name, country=country).insert()
            customers[name] = customer.id
        for who, day, total, status in [
            ("Ann", 1, 20.0, "paid"),
            ("Ann", 2, 35.0, "paid"),
            ("Ann", 5, 50.0, "paid"),
            ("Ann", 9, 30.0, "cancelled"),
            ("Bob", 2, 10.0, "paid"),
            ("Bob", 6, 25.0, "paid"),
            ("Eva", 3, 15.0, "paid"),
            ("Eva", 7, 40.0, "paid"),
        ]:
            await Order(
                customer_id=customers[who],
                placed=datetime.datetime(2026, 3, day),
                total=total,
                status=status,
            ).insert()
        yield database


def paid():
    return Order.find(Order.status == "paid")


def daily():
    return (
        paid()
        .frame()
        .time_bucket(Order.placed, "day")
        .agg(revenue=agg.Sum(Order.total))
        .sort("bucket")
    )


@pytest.mark.usefixtures("shop")
async def test_one_row_of_totals():
    """docs/frame/tutorial.md "1. How much, in one row"."""
    rows = await (
        Order.find()
        .frame()
        .group_by()
        .agg(orders=agg.Count(), revenue=agg.Sum(Order.total))
        .to_list()
    )
    assert rows == [{"orders": 8, "revenue": 225.0}]


@pytest.mark.usefixtures("shop")
async def test_one_number_comes_out_of_value():
    """docs/frame/tutorial.md "1. How much, in one row"."""
    number = await paid().frame().count().value()
    assert number == 7


@pytest.mark.usefixtures("shop")
async def test_a_row_for_each_status():
    """docs/frame/tutorial.md "2. A row for each group"."""
    rows = await (
        Order.find()
        .frame()
        .group_by("status")
        .agg(n=agg.Count(), revenue=agg.Sum(Order.total))
        .sort("status")
        .to_list()
    )
    assert rows == [
        {"status": "cancelled", "n": 1, "revenue": 30.0},
        {"status": "paid", "n": 7, "revenue": 195.0},
    ]


@pytest.mark.usefixtures("shop")
async def test_a_join_then_a_group_gives_the_revenue_of_each_country():
    """docs/frame/tutorial.md "3. Join another collection"."""
    rows = await (
        paid()
        .frame()
        .join(Customer, left_on=Order.customer_id, as_="customer")
        .group_by("customer.country")
        .agg(revenue=agg.Sum(Order.total), n=agg.Count())
        .sort("revenue")
        .to_list()
    )
    assert rows == [
        {"country": "DE", "revenue": 55.0, "n": 2},
        {"country": "NL", "revenue": 140.0, "n": 5},
    ]


@pytest.mark.usefixtures("shop")
async def test_when_makes_a_new_column_of_two_sizes():
    """docs/frame/tutorial.md "4. A new column"."""
    rows = await (
        paid()
        .frame()
        .join(Customer, left_on=Order.customer_id, as_="customer")
        .with_columns(size=agg.When(Order.total >= 30, "big", "small"))
        .sort("customer.name", "total")
        .select("customer.name", "total", "size")
        .to_list()
    )
    assert [
        (row["customer"]["name"], row["total"], row["size"]) for row in rows
    ] == [
        ("Ann", 20.0, "small"),
        ("Ann", 35.0, "big"),
        ("Ann", 50.0, "big"),
        ("Bob", 10.0, "small"),
        ("Bob", 25.0, "small"),
        ("Eva", 15.0, "small"),
        ("Eva", 40.0, "big"),
    ]


@pytest.mark.usefixtures("shop")
async def test_a_running_total_for_each_customer():
    """docs/frame/tutorial.md "5. A running total"."""
    rows = await (
        paid()
        .frame()
        .with_columns(
            running=agg.Sum(Order.total).over(
                partition_by=Order.customer_id,
                sort=Order.placed,
                window="running",
            )
        )
        .join(Customer, left_on=Order.customer_id, as_="customer")
        .sort("customer.name", "placed")
        .select("customer.name", "total", "running")
        .to_list()
    )
    assert [
        (row["customer"]["name"], row["total"], row["running"]) for row in rows
    ] == [
        ("Ann", 20.0, 20.0),
        ("Ann", 35.0, 55.0),
        ("Ann", 50.0, 105.0),
        ("Bob", 10.0, 10.0),
        ("Bob", 25.0, 35.0),
        ("Eva", 15.0, 15.0),
        ("Eva", 40.0, 55.0),
    ]


@pytest.mark.usefixtures("shop")
async def test_the_revenue_of_each_day_has_a_gap():
    """docs/frame/tutorial.md "6. A series with a gap"."""
    rows = await daily().to_list()
    assert [(row["bucket"], row["revenue"]) for row in rows] == [
        (datetime.datetime(2026, 3, 1), 20.0),
        (datetime.datetime(2026, 3, 2), 45.0),
        (datetime.datetime(2026, 3, 3), 15.0),
        (datetime.datetime(2026, 3, 5), 50.0),
        (datetime.datetime(2026, 3, 6), 25.0),
        (datetime.datetime(2026, 3, 7), 40.0),
    ]


@pytest.mark.usefixtures("shop")
async def test_densify_fills_the_gap_and_a_window_averages_the_last_three_days():
    """docs/frame/tutorial.md "7. Fill the gap, then average"."""
    rows = await (
        daily()
        .densify("bucket", step=1, unit="day")
        .fill_null(revenue=0)
        .with_columns(
            avg3=agg.Avg("revenue").over(sort="bucket", window=agg.Rows(-2, 0))
        )
        .to_list()
    )
    assert [
        (row["bucket"].day, row["revenue"], round(row["avg3"], 2))
        for row in rows
    ] == [
        (1, 20.0, 20.0),
        (2, 45.0, 32.5),
        (3, 15.0, 26.67),
        (4, 0, 20.0),
        (5, 50.0, 21.67),
        (6, 25.0, 25.0),
        (7, 40.0, 38.33),
    ]


@pytest.mark.usefixtures("shop")
async def test_the_three_biggest_and_the_last_two_orders():
    """docs/frame/tutorial.md "8. The biggest and the latest"."""
    biggest = await (
        paid().frame().sort("-total").head(3).select("total").to_list()
    )
    assert [row["total"] for row in biggest] == [50.0, 40.0, 35.0]
    latest = await (
        paid().frame().sort("placed").tail(2).select("total").to_list()
    )
    assert [row["total"] for row in latest] == [25.0, 40.0]


@pytest.mark.usefixtures("shop")
def test_a_typo_is_an_error_where_it_is_written_with_a_hint():
    """docs/frame/tutorial.md "9. When something is wrong"."""
    with pytest.raises(QueryError, match="did you mean 'status'"):
        Order.find().frame().group_by("statuss")


@pytest.mark.usefixtures("shop")
def test_the_columns_are_known_before_the_run():
    """docs/frame/tutorial.md "9. When something is wrong"."""
    frame = Order.find().frame().group_by("status").agg(n=agg.Count())
    assert frame.columns == ["status", "n"]


@pytest.mark.usefixtures("shop")
async def test_explain_gives_the_plan_of_the_server():
    """docs/frame/tutorial.md "9. When something is wrong"."""
    plan = await paid().frame().sort("placed").explain()
    assert "stages" in plan or "queryPlanner" in plan

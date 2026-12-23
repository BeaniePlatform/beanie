"""Windows by rows and by value (docs/frame/series.md "Windows by rows and by
days", docs/frame/columns.md "Functions"): `agg.Rows` and `agg.Range` in
`over(window=...)`, the accumulators that have an `over` form, and the window
columns that later steps may use.

Pipeline shapes are compared as plain data (a field object compares equal to
anything), so a stage is turned into json first."""

import datetime
import json

import pytest
from pydantic import BaseModel
from pymongo.errors import OperationFailure

from beanie import Document, agg
from beanie.exceptions import BeanieError, ExternalError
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
    placed: datetime.datetime | None = None


class Product(Document):
    name: str
    category: str
    price: float


@pytest.fixture
async def database():
    async with init(Order, Product) as database:
        yield database


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def orders():
    return Order.find().frame()


def over(window, sort="placed"):
    return orders().with_columns(
        n=agg.Sum(agg.Size(Order.items)).over(sort=sort, window=window)
    )


def window_of(frame):
    return stages(frame)[0]["$setWindowFields"]["output"]["n"]["window"]


# ------------------------------------------------------------ shapes


def test_rows_is_the_same_as_a_pair_of_numbers(database):
    assert window_of(over(agg.Rows(-2, 0))) == {"documents": [-2, 0]}
    assert window_of(over((-2, 0))) == {"documents": [-2, 0]}


def test_rows_takes_unbounded_and_current(database):
    window = window_of(over(agg.Rows("unbounded", "current")))
    assert window == {"documents": ["unbounded", "current"]}


def test_range_of_numbers_has_no_unit(database):
    assert window_of(over(agg.Range(-10, 10), sort="items.qty")) == {
        "range": [-10, 10]
    }


def test_range_of_dates_has_a_unit(database):
    window = window_of(over(agg.Range(-7, 0, unit="day")))
    assert window == {"range": [-7, 0], "unit": "day"}


def test_range_takes_unbounded_and_current(database):
    window = window_of(over(agg.Range("unbounded", "current", unit="week")))
    assert window == {"range": ["unbounded", "current"], "unit": "week"}


def test_range_with_a_sort_field_object(database):
    frame = orders().with_columns(
        n=agg.Sum(agg.Size(Order.items)).over(
            sort=Order.placed, window=agg.Range(-7, 0, unit="day")
        )
    )
    assert stages(frame) == [
        {
            "$setWindowFields": {
                "sortBy": {"placed": 1},
                "output": {
                    "n": {
                        "$sum": {"$size": "$items"},
                        "window": {"range": [-7, 0], "unit": "day"},
                    }
                },
            }
        }
    ]


# ------------------------------------------------------------ errors


def test_range_needs_a_sort(database):
    with pytest.raises(ValueError, match="needs a sort"):
        over(agg.Range(-7, 0, unit="day"), sort=None)


def test_range_needs_exactly_one_sort_field(database):
    with pytest.raises(ValueError, match="one sort field"):
        over(agg.Range(-7, 0, unit="day"), sort=["placed", "total"])


def test_range_with_an_unknown_unit_names_the_units(database):
    with pytest.raises(ValueError, match=r"unit.*day"):
        agg.Range(-7, 0, unit="days")


def test_range_bounds_must_be_numbers_or_the_words(database):
    with pytest.raises(ValueError, match="unbounded"):
        agg.Range("start", 0)
    with pytest.raises(ValueError, match="unbounded"):
        agg.Rows(True, 0)


def test_the_lower_bound_cannot_be_after_the_upper_one(database):
    with pytest.raises(ValueError, match="before"):
        agg.Range(1, -1)
    with pytest.raises(ValueError, match="before"):
        agg.Rows(1, -1)


# ------------------------------------------------------------ on data


def item():
    return OrderLinePart(sku="x", qty=1, price=1.0)


@pytest.fixture
async def dated(database):
    start = datetime.datetime(2026, 1, 1)
    customer = BuyerPart(country="DE", tier="a")
    # days 0, 1, 2, 5, 6, 10 with 1 item each
    for day in (0, 1, 2, 5, 6, 10):
        await Order(
            customer=customer,
            items=[item()],
            placed=start + datetime.timedelta(days=day),
        ).insert()


async def test_a_range_of_days_sums_the_items_of_those_days(dated):
    rows = await over(agg.Range(-2, 0, unit="day")).sort("placed").to_list()
    assert [r["n"] for r in rows] == [1, 2, 3, 1, 2, 1]


async def test_rows_on_the_same_data_count_rows_not_days(dated):
    rows = await over(agg.Rows(-2, 0)).sort("placed").to_list()
    assert [r["n"] for r in rows] == [1, 2, 3, 3, 3, 3]


async def test_a_range_of_numbers_sums_the_near_prices(database):
    for price in (1.0, 2.0, 3.0, 10.0):
        await Product(name="p", category="c", price=price).insert()
    rows = (
        await Product.find()
        .frame()
        .with_columns(
            near=agg.Sum(Product.price).over(
                sort=Product.price, window=agg.Range(-1, 1)
            )
        )
        .sort("price")
        .to_list()
    )
    assert [r["near"] for r in rows] == [
        pytest.approx(3.0),
        pytest.approx(6.0),
        pytest.approx(5.0),
        pytest.approx(10.0),
    ]


async def test_range_over_an_object_id_is_refused_by_mongodb(dated):
    # Not our check: MongoDB wants a number or a date as the sort field.
    # The test records the fact (checked on 8.0) so the docs can say it.
    with pytest.raises(OperationFailure) as caught:
        await over(agg.Range(-2, 0), sort="_id").to_list()
    assert isinstance(caught.value, ExternalError)
    assert "operation failed" in str(caught.value)
    assert isinstance(caught.value.__cause__, OperationFailure)
    assert "Expected the sortBy field to be a number, but it was objectId" in (
        str(caught.value.__cause__)
    )


# ------------------------------------- .over for the other accumulators


@pytest.mark.parametrize(
    "accumulator, operation",
    [
        (agg.Count(), {"$sum": 1}),
        (agg.Std("price"), {"$stdDevSamp": "$price"}),
        (agg.StdPop("price"), {"$stdDevPop": "$price"}),
        (agg.First("price"), {"$first": "$price"}),
        (agg.Last("price"), {"$last": "$price"}),
        (agg.Push("price"), {"$push": "$price"}),
        (agg.AddToSet("price"), {"$addToSet": "$price"}),
        (
            agg.Median("price", approximate=True),
            {"$median": {"input": "$price", "method": "approximate"}},
        ),
    ],
)
def test_every_accumulator_but_one_has_over(database, accumulator, operation):
    frame = (
        Product.find()
        .frame()
        .with_columns(w=accumulator.over(sort="price", window=3))
    )
    assert stages(frame) == [
        {
            "$setWindowFields": {
                "sortBy": {"price": 1},
                "output": {
                    "w": {**operation, "window": {"documents": [-2, 0]}}
                },
            }
        }
    ]


def test_quantile_has_over(database):
    window = agg.Quantile("price", [0.5, 0.9]).over(sort="price", window=3)
    assert window.operation["window"] == {"documents": [-2, 0]}
    assert "$percentile" in window.operation


@pytest.mark.parametrize(
    "accumulator", [agg.First("price"), agg.Last("price")]
)
def test_first_and_last_need_a_sort_even_without_a_window(
    database, accumulator
):
    with pytest.raises(ValueError, match="needs a sort"):
        accumulator.over()


def test_count_distinct_has_no_window_form_and_says_why(database):
    with pytest.raises(ValueError, match="AddToSet"):
        agg.CountDistinct("price").over(sort="price", window=3)


def test_the_errors_are_beanie_errors(database):
    with pytest.raises(BeanieError):
        agg.Rows(1, -1)
    with pytest.raises(BeanieError):
        agg.CountDistinct("price").over(sort="price", window=3)


@pytest.fixture
async def priced(database):
    for price in (1.0, 2.0, 4.0, 8.0):
        await Product(name="p", category="c", price=price).insert()


async def run(**columns):
    return (
        await Product.find()
        .frame()
        .with_columns(**columns)
        .sort("price")
        .to_list()
    )


async def test_a_rolling_count_and_last_are_computed_on_data(priced):
    rows = await run(
        n=agg.Count().over(sort="price", window=agg.Range(-2, 0)),
        last=agg.Last("price").over(sort="price", window="running"),
        first=agg.First("price").over(sort="price", window=2),
    )
    assert [r["n"] for r in rows] == [1, 2, 2, 1]
    assert [r["last"] for r in rows] == [1.0, 2.0, 4.0, 8.0]
    assert [r["first"] for r in rows] == [1.0, 1.0, 2.0, 4.0]


async def test_a_rolling_deviation_and_list_are_computed_on_data(priced):
    rows = await run(
        std=agg.StdPop("price").over(sort="price", window=2),
        items=agg.Push("price").over(sort="price", window=2),
    )
    assert [r["items"] for r in rows] == [
        [1.0],
        [1.0, 2.0],
        [2.0, 4.0],
        [4.0, 8.0],
    ]
    assert rows[0]["std"] == pytest.approx(0.0)
    assert rows[1]["std"] == pytest.approx(0.5)


# ------------------------------------- window columns are known names


@pytest.mark.parametrize("kind", ["rank", "sum"])
def test_a_window_column_can_be_used_by_the_next_steps(database, kind):
    window = (
        agg.Rank().over(sort="price")
        if kind == "rank"
        else agg.Sum(Product.price).over(window="all")
    )
    built = (
        Product.find()
        .frame()
        .with_columns(place=window)
        .sort("place")
        .select("name", "place")
    )
    kinds = [next(iter(s)) for s in stages(built)]
    assert kinds == ["$setWindowFields", "$sort", "$project"]


@pytest.mark.parametrize(
    "make",
    [
        lambda w: Product.price / w,
        lambda w: w * Product.price,
        lambda w: Product.price - w,
    ],
)
def test_a_window_inside_an_expression_is_lifted_into_a_column(database, make):
    window = agg.Sum(Product.price).over(window="all")
    built = Product.find().frame().with_columns(x=make(window))
    kinds = [next(iter(s)) for s in stages(built)]
    assert kinds == ["$setWindowFields", "$set", "$unset"]


def test_a_ranking_needs_a_sort(database):
    with pytest.raises(ValueError, match="sort"):
        agg.Rank().over(sort=None)

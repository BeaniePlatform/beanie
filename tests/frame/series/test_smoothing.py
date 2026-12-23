"""`agg.ExpMovingAvg` is the exponential moving average (docs/frame/series.md
"Smoothing", docs/frame/recipes.md "A smoothed daily series"): the
`$expMovingAvg` window it builds over a sorted series, the arguments it
refuses and the numbers it gives.

Pipeline shapes are compared as plain data (a field object compares equal to
anything), so a stage is turned into json first."""

import json

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Price(Document):
    ticker: str
    day: int
    price: float | None = None


@pytest.fixture
async def database():
    async with init(Price) as database:
        yield database


def prices():
    return Price.find().frame()


def window_of(frame, column="ema"):
    stages = json.loads(json.dumps(frame.get_aggregation_pipeline()))
    return stages[0]["$setWindowFields"]


def test_alpha_builds_one_window_stage(database):
    built = prices().with_columns(
        ema=agg.ExpMovingAvg(Price.price, alpha=0.5).over(
            sort="day", partition_by="ticker"
        )
    )
    assert window_of(built) == {
        "partitionBy": "$ticker",
        "sortBy": {"day": 1},
        "output": {
            "ema": {"$expMovingAvg": {"input": "$price", "alpha": 0.5}}
        },
    }


def test_n_periods_build_the_n_argument(database):
    built = prices().with_columns(
        ema=agg.ExpMovingAvg("price", n=3).over(sort="day")
    )
    output = window_of(built)["output"]["ema"]
    assert output == {"$expMovingAvg": {"input": "$price", "N": 3}}


def test_a_window_argument_is_refused():
    with pytest.raises(TypeError):
        agg.ExpMovingAvg("price", n=3).over(sort="day", window="running")


def test_a_sort_is_required():
    with pytest.raises(TypeError):
        agg.ExpMovingAvg("price", n=3).over()
    with pytest.raises(QueryError, match="sort"):
        agg.ExpMovingAvg("price", n=3).over(sort=[])


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"alpha": 0.5, "n": 3},
        {"alpha": 0},
        {"alpha": 1},
        {"alpha": 1.5},
        {"alpha": True},
        {"n": 0},
        {"n": 2.5},
        {"n": True},
    ],
)
def test_exactly_one_of_alpha_and_n_in_range_is_accepted(kwargs):
    with pytest.raises(QueryError):
        agg.ExpMovingAvg("price", **kwargs)


def test_the_error_names_the_arguments():
    with pytest.raises(QueryError, match="alpha"):
        agg.ExpMovingAvg("price")


# ------------------------------------------------------------ on real data


@pytest.fixture
async def series(database):
    for ticker, day, price in [
        ("A", 1, 10.0),
        ("A", 2, 20.0),
        ("A", 3, 30.0),
        ("B", 1, 100.0),
        ("B", 2, 200.0),
    ]:
        await Price(ticker=ticker, day=day, price=price).insert()


def column(rows, ticker):
    return [
        r["ema"]
        for r in sorted(rows, key=lambda r: r["day"])
        if r["ticker"] == ticker
    ]


async def test_alpha_gives_the_averages_on_data(series):
    rows = await (
        prices()
        .with_columns(
            ema=agg.ExpMovingAvg(Price.price, alpha=0.5).over(
                sort="day", partition_by="ticker"
            )
        )
        .to_list()
    )
    assert column(rows, "A") == pytest.approx([10.0, 15.0, 22.5])
    assert column(rows, "B") == pytest.approx([100.0, 150.0])


async def test_n_is_alpha_of_two_over_n_plus_one(series):
    rows = await (
        prices()
        .with_columns(
            ema=agg.ExpMovingAvg("price", n=3).over(
                sort="day", partition_by="ticker"
            )
        )
        .to_list()
    )
    assert column(rows, "A") == pytest.approx([10.0, 15.0, 22.5])

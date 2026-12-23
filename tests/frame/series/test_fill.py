"""`forward_fill()` and `backward_fill()` close the gaps of an ordered series
with the last (or next) known value (docs/frame/series.md "Fill the empty
values", docs/frame/columns.md "forward_fill and backward_fill"): the `$fill`
stage with the method `locf`, the arguments it refuses and the rows it gives.

Pipeline shapes are compared as plain data (a field object compares equal to
anything), so a stage is turned into json first."""

import json

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Price(Document):
    ticker: str
    day: int
    price: float | None = None
    volume: int | None = None


@pytest.fixture
async def database():
    async with init(Price) as database:
        yield database


def prices():
    return Price.find().frame()


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def fill_of(frame):
    return stages(frame)[-1]["$fill"]


def test_forward_fill_is_one_fill_stage(database):
    built = prices().forward_fill("price", sort="day")
    assert fill_of(built) == {
        "sortBy": {"day": 1},
        "output": {"price": {"method": "locf"}},
    }


def test_fill_partitions_by_one_field(database):
    built = prices().forward_fill("price", sort="day", partition_by="ticker")
    assert fill_of(built)["partitionByFields"] == ["ticker"]


def test_fill_partitions_by_a_list_and_by_model_fields(database):
    built = prices().forward_fill(
        Price.price,
        sort=Price.day,
        partition_by=[Price.ticker, "volume"],
    )
    fill = fill_of(built)
    assert fill["partitionByFields"] == ["ticker", "volume"]
    assert list(fill["output"]) == ["price"]


def test_several_columns_go_into_one_stage(database):
    built = prices().forward_fill("price", "volume", sort="day")
    assert list(fill_of(built)["output"]) == ["price", "volume"]


def test_sort_directions_and_several_fields_are_read(database):
    built = prices().forward_fill("price", sort=["-day", "ticker"])
    assert fill_of(built)["sortBy"] == {"day": -1, "ticker": 1}


def test_backward_fill_flips_the_sort(database):
    built = prices().backward_fill("price", sort=["day", "-ticker"])
    fill = fill_of(built)
    assert fill["sortBy"] == {"day": -1, "ticker": 1}
    assert fill["output"] == {"price": {"method": "locf"}}


def test_a_filter_before_is_not_lost(database):
    built = (
        prices().filter(Price.ticker == "A").forward_fill("price", sort="day")
    )
    kinds = [next(iter(s)) for s in stages(built)]
    assert kinds == ["$match", "$fill"]


@pytest.mark.parametrize("verb", ["forward_fill", "backward_fill"])
def test_a_fill_needs_columns(database, verb):
    with pytest.raises(QueryError, match=verb):
        getattr(prices(), verb)(sort="day")


@pytest.mark.parametrize("verb", ["forward_fill", "backward_fill"])
def test_a_fill_needs_a_sort(database, verb):
    with pytest.raises(TypeError):
        getattr(prices(), verb)("price")


@pytest.mark.parametrize("verb", ["forward_fill", "backward_fill"])
@pytest.mark.parametrize(
    "kwargs",
    [
        {"sort": "dya"},
        {"sort": "day", "partition_by": "tickr"},
    ],
)
def test_a_typo_in_the_sort_or_the_partition_is_refused(
    database, verb, kwargs
):
    with pytest.raises(QueryError, match="did you mean"):
        getattr(prices(), verb)("price", **kwargs)


@pytest.mark.parametrize("verb", ["forward_fill", "backward_fill"])
def test_a_typo_in_a_column_is_refused_with_the_closest_name(database, verb):
    with pytest.raises(QueryError, match="did you mean 'price'"):
        getattr(prices(), verb)("prise", sort="day")


def test_an_empty_sort_is_refused(database):
    with pytest.raises(QueryError, match="sort"):
        prices().forward_fill("price", sort=[])


def test_the_columns_stay_known_after_a_fill(database):
    built = prices().forward_fill("price", sort="day")
    with pytest.raises(QueryError):
        built.sort("nope")


# ------------------------------------------------------------ on real data


@pytest.fixture
async def series(database):
    rows = [
        ("A", 1, 10.0, 100),
        ("A", 2, None, None),
        ("A", 3, None, 300),
        ("A", 4, 13.0, None),
        ("B", 1, None, 5),
        ("B", 2, 20.0, None),
        ("B", 3, None, 7),
    ]
    for ticker, day, price, volume in rows:
        await Price(
            ticker=ticker, day=day, price=price, volume=volume
        ).insert()
    # a document where the field is missing, not null
    await Price.get_pymongo_collection().insert_one(
        {"ticker": "C", "day": 1, "price": 1.5}
    )
    await Price.get_pymongo_collection().insert_one({"ticker": "C", "day": 2})


def series_of(rows, ticker, column):
    return [
        r.get(column)
        for r in sorted(rows, key=lambda r: r["day"])
        if r["ticker"] == ticker
    ]


async def test_forward_fill_runs_per_ticker(series):
    rows = (
        await prices()
        .forward_fill("price", sort="day", partition_by="ticker")
        .to_list()
    )
    assert series_of(rows, "A", "price") == [10.0, 10.0, 10.0, 13.0]
    # the first value of B is a gap with nothing before it: it stays null
    assert series_of(rows, "B", "price") == [None, 20.0, 20.0]


async def test_a_missing_field_is_a_gap_too(series):
    rows = (
        await prices()
        .forward_fill("price", sort="day", partition_by="ticker")
        .to_list()
    )
    assert series_of(rows, "C", "price") == [1.5, 1.5]


async def test_without_partition_the_series_is_one(series):
    rows = (
        await prices()
        .filter(Price.ticker == "A")
        .forward_fill("price", sort="day")
        .sort("day")
        .to_list()
    )
    assert [r["price"] for r in rows] == [10.0, 10.0, 10.0, 13.0]


async def test_backward_fill_runs_per_ticker(series):
    rows = (
        await prices()
        .backward_fill("price", sort="day", partition_by="ticker")
        .to_list()
    )
    assert series_of(rows, "A", "price") == [10.0, 13.0, 13.0, 13.0]
    # nothing after the last day of B: it stays null
    assert series_of(rows, "B", "price") == [20.0, 20.0, None]


async def test_two_columns_are_filled_together(series):
    rows = (
        await prices()
        .forward_fill("price", "volume", sort="day", partition_by="ticker")
        .to_list()
    )
    assert series_of(rows, "A", "volume") == [100, 100, 300, 300]
    assert series_of(rows, "A", "price") == [10.0, 10.0, 10.0, 13.0]


async def test_a_fill_can_be_followed_by_other_steps(series):
    rows = (
        await prices()
        .forward_fill("price", sort="day", partition_by="ticker")
        .filter(Price.ticker == "A")
        .sort("day")
        .select("day", "price")
        .to_list()
    )
    assert [r["price"] for r in rows] == [10.0, 10.0, 10.0, 13.0]

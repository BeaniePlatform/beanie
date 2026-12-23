"""`Frame.tail(n)` gives the last n rows of a sorted result, still in the order
of the sort (docs/frame/columns.md "tail"). MongoDB has no order without a
sort, so a tail needs one: the stages it builds, the steps that lose the order
and the rows it gives."""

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
    volume: int | None = None


@pytest.fixture
async def database():
    async with init(Price) as database:
        yield database


def prices():
    return Price.find().frame()


def plain(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


@pytest.fixture
async def data(database):
    for ticker, day, price in [
        ("A", 1, 10.0),
        ("A", 2, 12.0),
        ("A", 3, 11.0),
        ("A", 4, 15.0),
        ("A", 5, 14.0),
        ("B", 1, 5.0),
        ("B", 2, 6.0),
    ]:
        await Price(ticker=ticker, day=day, price=price).insert()


# ------------------------------------------------------------ the pipeline


def test_the_stages_are_reverse_sort_limit_sort(database):
    stages = plain(prices().sort("day").tail(2))
    assert stages == [
        {"$sort": {"day": 1}},
        {"$sort": {"day": -1}},
        {"$limit": 2},
        {"$sort": {"day": 1}},
    ]


def test_every_key_of_the_sort_is_turned(database):
    stages = plain(prices().sort("ticker", "-day").tail(3))
    assert stages[1] == {"$sort": {"ticker": -1, "day": 1}}
    assert stages[3] == {"$sort": {"ticker": 1, "day": -1}}


def test_a_sort_that_follows_a_filter_is_found(database):
    frame = prices().sort("day").filter(Price.ticker == "A").tail(2)
    assert plain(frame)[-1] == {"$sort": {"day": 1}}


@pytest.mark.parametrize("n", [0, -1, 2.5, "2", True, None])
def test_n_is_a_positive_whole_number(database, n):
    with pytest.raises(QueryError, match="positive"):
        prices().sort("day").tail(n)


# ------------------------------------------------------------ no sort


def test_without_a_sort_it_is_refused(database):
    with pytest.raises(QueryError, match="sort"):
        prices().tail(2)


def test_a_filter_alone_is_not_an_order(database):
    with pytest.raises(QueryError, match="sort"):
        prices().filter(Price.day > 1).tail(2)


@pytest.mark.parametrize(
    "build",
    [
        lambda f: f.group_by("ticker").agg(n=agg.Count()),
        lambda f: f.unique("ticker"),
        lambda f: f.sample(2),
        lambda f: f.concat(Price),
        lambda f: f.with_columns(
            s=agg.Sum("price").over(partition_by="ticker")
        ),
        lambda f: f.raw_stage({"$sample": {"size": 2}}),
    ],
    ids=["group_by", "unique", "sample", "concat", "window", "raw_stage"],
)
def test_a_step_that_loses_the_order_after_the_sort_is_refused(
    database, build
):
    with pytest.raises(QueryError, match="sort"):
        build(prices().sort("day")).tail(2)


def test_a_new_sort_after_such_a_step_is_an_order_again(database):
    frame = (
        prices()
        .sort("day")
        .group_by("ticker")
        .agg(n=agg.Count())
        .sort("ticker")
        .tail(1)
    )
    assert plain(frame)[-1] == {"$sort": {"ticker": 1}}


@pytest.mark.parametrize(
    "build",
    [
        lambda f: f.filter(Price.day > 1),
        lambda f: f.with_columns(x=agg.Col("price") * 2),
        lambda f: f.select("day", "price"),
        lambda f: f.drop("volume"),
        lambda f: f.rename(price="cost"),
        lambda f: f.skip(1),
        lambda f: f.limit(4),
        lambda f: f.fill_null(price=0),
        lambda f: f.drop_nulls("price"),
    ],
    ids=[
        "filter",
        "with_columns",
        "select",
        "drop",
        "rename",
        "skip",
        "limit",
        "fill_null",
        "drop_nulls",
    ],
)
def test_steps_that_keep_the_order_are_allowed_after_the_sort(database, build):
    stages = build(prices().sort("day")).tail(2).get_aggregation_pipeline()
    assert stages[0] == {"$sort": {"day": 1}}
    assert stages[-3:] == [
        {"$sort": {"day": -1}},
        {"$limit": 2},
        {"$sort": {"day": 1}},
    ]


# ------------------------------------------------------------ real rows


async def test_the_last_rows_in_the_order_of_the_sort(data):
    rows = (
        await prices()
        .filter(Price.ticker == "A")
        .sort("day")
        .tail(2)
        .to_list()
    )
    assert [r["day"] for r in rows] == [4, 5]


async def test_descending_sort_gives_the_last_in_that_order(data):
    rows = (
        await prices()
        .filter(Price.ticker == "A")
        .sort("-day")
        .tail(2)
        .to_list()
    )
    assert [r["day"] for r in rows] == [2, 1]


async def test_a_tail_of_two_keys_is_the_end_of_the_whole_order(data):
    rows = await prices().sort("ticker", "-day").tail(3).to_list()
    # A5 A4 A3 A2 A1 B2 B1 is the whole order
    assert [(r["ticker"], r["day"]) for r in rows] == [
        ("A", 1),
        ("B", 2),
        ("B", 1),
    ]


async def test_more_than_the_rows_gives_all_of_them_in_order(data):
    rows = await prices().sort("day", "ticker").tail(100).to_list()
    assert len(rows) == 7
    assert [(r["day"], r["ticker"]) for r in rows] == sorted(
        (r["day"], r["ticker"]) for r in rows
    )


async def test_it_is_the_same_as_the_end_of_the_whole_sorted_list(data):
    whole = await prices().sort("day", "ticker").to_list()
    tail = await prices().sort("day", "ticker").tail(3).to_list()
    assert [r["_id"] for r in tail] == [r["_id"] for r in whole[-3:]]


async def test_a_tail_after_a_filter_and_a_new_column_keeps_the_order(data):
    rows = await (
        prices()
        .sort("day")
        .filter(Price.ticker == "A")
        .with_columns(double=agg.Col("price") * 2)
        .tail(2)
        .to_list()
    )
    assert [(r["day"], r["double"]) for r in rows] == [(4, 30.0), (5, 28.0)]


async def test_after_a_limit_it_takes_the_end_of_those_rows(data):
    rows = await (
        prices()
        .filter(Price.ticker == "A")
        .sort("day")
        .limit(4)
        .tail(2)
        .to_list()
    )
    assert [r["day"] for r in rows] == [3, 4]


async def test_a_tail_of_a_tail_is_the_end_of_the_end(data):
    rows = await (
        prices()
        .filter(Price.ticker == "A")
        .sort("day")
        .tail(3)
        .tail(2)
        .to_list()
    )
    assert [r["day"] for r in rows] == [4, 5]


async def test_steps_can_follow_a_tail(data):
    rows = await (
        prices()
        .filter(Price.ticker == "A")
        .sort("day")
        .tail(3)
        .group_by("ticker")
        .agg(n=agg.Count(), top=agg.Max("price"))
        .to_list()
    )
    assert rows == [{"ticker": "A", "n": 3, "top": 15.0}]


async def test_a_sorted_grouped_result_gives_its_last_row(data):
    rows = await (
        prices()
        .group_by("ticker")
        .agg(n=agg.Count())
        .sort("ticker")
        .tail(1)
        .to_list()
    )
    assert rows == [{"ticker": "B", "n": 2}]


def test_the_columns_do_not_change(database):
    frame = prices().sort("day").tail(2)
    assert frame.columns == prices().columns

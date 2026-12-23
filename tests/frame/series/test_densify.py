"""`densify()` adds the rows a series lacks (docs/frame/series.md "Add the
missing rows: densify", docs/frame/columns.md "densify"): the `$densify` stage
it builds, the arguments it refuses, and the rows it gives on real data.

Pipeline shapes are compared as plain data (a field object compares equal to
anything), so a stage is turned into json first."""

import datetime
import json

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Price(Document):
    ticker: str
    day: int
    price: float | None = None
    volume: int | None = None


class Reading(BaseModel):
    day: int


class Sale(Document):
    country: str
    placed: datetime.datetime | None = None
    reading: Reading | None = None


@pytest.fixture
async def database():
    async with init(Price, Sale) as database:
        yield database


def prices():
    return Price.find().frame()


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def spec_of(frame):
    return stages(frame)[-1]["$densify"]


def test_one_series_spans_the_full_range_of_its_values(database):
    built = prices().densify("day", step=1)
    assert spec_of(built) == {
        "field": "day",
        "range": {"step": 1, "bounds": "full"},
    }


def test_partitions_span_their_own_range(database):
    built = prices().densify("day", step=1, partition_by="ticker")
    assert spec_of(built) == {
        "field": "day",
        "partitionByFields": ["ticker"],
        "range": {"step": 1, "bounds": "partition"},
    }


def test_every_partition_spans_the_full_range_on_request(database):
    built = prices().densify(
        "day", step=1, partition_by="ticker", bounds="full"
    )
    assert spec_of(built)["range"]["bounds"] == "full"


def test_explicit_bounds_and_a_unit_go_into_the_range(database):
    built = (
        Sale.find()
        .frame()
        .densify("placed", step=2, unit="week", bounds=(1, 10))
    )
    assert spec_of(built)["range"] == {
        "step": 2,
        "unit": "week",
        "bounds": [1, 10],
    }


def test_model_fields_and_a_list_of_partitions_are_read(database):
    built = prices().densify(
        Price.day,
        step=1,
        partition_by=[Price.ticker, "volume"],
    )
    spec = spec_of(built)
    assert spec["field"] == "day"
    assert spec["partitionByFields"] == ["ticker", "volume"]


def test_a_filter_before_is_not_lost(database):
    built = prices().filter(Price.ticker == "A").densify("day", step=1)
    assert [next(iter(s)) for s in stages(built)] == ["$match", "$densify"]


def test_densify_needs_a_step(database):
    with pytest.raises(TypeError):
        prices().densify("day")


@pytest.mark.parametrize("step", [0, -1, True, "1", None])
def test_a_bad_step_is_refused(database, step):
    with pytest.raises(QueryError, match="step"):
        prices().densify("day", step=step)


def test_a_bad_unit_is_refused(database):
    with pytest.raises(QueryError, match="unit"):
        prices().densify("day", step=1, unit="days")


@pytest.mark.parametrize("bounds", ["all", (1,), (1, 2, 3), 5])
def test_bad_bounds_are_refused(database, bounds):
    with pytest.raises(QueryError, match="bounds"):
        prices().densify("day", step=1, bounds=bounds)


def test_partition_bounds_need_a_partition(database):
    with pytest.raises(QueryError, match="partition_by"):
        prices().densify("day", step=1, bounds="partition")


def test_a_typo_in_the_field_is_refused_with_the_closest_name(database):
    with pytest.raises(QueryError, match="did you mean 'day'"):
        prices().densify("dya", step=1)


def test_a_typo_in_the_partition_is_refused_with_the_closest_name(database):
    with pytest.raises(QueryError, match="did you mean 'ticker'"):
        prices().densify("day", step=1, partition_by="tickr")


@pytest.fixture
async def series(database):
    for ticker, day, price in [
        ("A", 1, 10.0),
        ("A", 4, 13.0),
        ("B", 3, 20.0),
        ("B", 5, 22.0),
    ]:
        await Price(ticker=ticker, day=day, price=price).insert()


def days(rows, ticker):
    return sorted(r["day"] for r in rows if r["ticker"] == ticker)


async def test_every_ticker_gets_the_numbers_between_its_days(series):
    rows = (
        await prices().densify("day", step=1, partition_by="ticker").to_list()
    )
    assert days(rows, "A") == [1, 2, 3, 4]
    assert days(rows, "B") == [3, 4, 5]


async def test_every_ticker_gets_the_full_range_on_request(series):
    rows = await (
        prices()
        .densify("day", step=1, partition_by="ticker", bounds="full")
        .to_list()
    )
    assert days(rows, "B") == [1, 2, 3, 4, 5]


async def test_a_step_of_two_skips_a_number(series):
    rows = await (
        prices().filter(Price.ticker == "A").densify("day", step=2).to_list()
    )
    # the new row holds the key field only, so no ticker to select by
    assert sorted(r["day"] for r in rows) == [1, 3, 4]


async def test_new_rows_have_the_keys_and_no_other_field(series):
    rows = (
        await prices().densify("day", step=1, partition_by="ticker").to_list()
    )
    new = [r for r in rows if r["ticker"] == "A" and r["day"] == 2]
    assert len(new) == 1
    assert "price" not in new[0]


async def test_a_densified_series_can_be_forward_filled(series):
    rows = await (
        prices()
        .densify("day", step=1, partition_by="ticker")
        .forward_fill("price", sort="day", partition_by="ticker")
        .filter(Price.ticker == "A")
        .sort("day")
        .to_list()
    )
    assert [(r["day"], r["price"]) for r in rows] == [
        (1, 10.0),
        (2, 10.0),
        (3, 10.0),
        (4, 13.0),
    ]


async def test_dates_need_a_unit_and_get_it(database):
    for day in (1, 2, 5):
        await Sale(
            country="NL", placed=datetime.datetime(2026, 1, day)
        ).insert()
    rows = await (
        Sale.find()
        .frame()
        .densify("placed", step=1, unit="day")
        .sort("placed")
        .to_list()
    )
    assert [r["placed"].day for r in rows] == [1, 2, 3, 4, 5]


def test_a_path_into_an_object_has_no_known_kind_and_is_left_to_the_server(
    database,
):
    frame = Sale.find().frame().densify("reading.day", step=1)
    assert spec_of(frame)["field"] == "reading.day"
    with_unit = Sale.find().frame().densify("reading.day", step=1, unit="day")
    assert spec_of(with_unit)["range"]["unit"] == "day"

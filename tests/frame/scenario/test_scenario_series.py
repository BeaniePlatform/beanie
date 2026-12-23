"""docs/frame/series.md: the data of the page, every step in the order the page
uses them, the results it prints, "Weeks and months" and "Things to know"."""

import datetime

import pytest
from pymongo.errors import OperationFailure

from beanie import Document, agg
from tests.support.database import init, require_server_version

pytestmark = pytest.mark.scenario


class Price(Document):
    ticker: str
    day: datetime.datetime
    price: float | None = None


def march(day):
    return datetime.datetime(2026, 3, day)


@pytest.fixture
async def database():
    async with init(Price) as database:
        yield database


@pytest.fixture
async def prices(database):
    for ticker, day, price in [
        ("A", 1, 10.0),
        ("A", 2, 12.0),
        ("A", 4, 11.0),
        ("A", 5, None),
        ("B", 2, 100.0),
        ("B", 5, 103.0),
    ]:
        await Price(ticker=ticker, day=march(day), price=price).insert()


def dense():
    return (
        Price.find()
        .frame()
        .densify("day", step=1, unit="day", partition_by="ticker")
    )


def filled():
    return dense().forward_fill("price", sort="day", partition_by="ticker")


def series(rows, ticker, key="price"):
    return [row.get(key) for row in rows if row["ticker"] == ticker]


@pytest.mark.usefixtures("prices")
async def test_densify_adds_the_days_of_each_ticker_between_its_own_first_and_last():
    """docs/frame/series.md "Add the missing rows: densify"."""
    rows = await dense().sort("ticker", "day").to_list()
    days = {
        ticker: [row["day"].day for row in rows if row["ticker"] == ticker]
        for ticker in ("A", "B")
    }
    assert days == {"A": [1, 2, 3, 4, 5], "B": [2, 3, 4, 5]}
    made = [
        row for row in rows if row["ticker"] == "A" and row["day"].day == 3
    ]
    assert set(made[0]) == {"day", "ticker"}


@pytest.mark.usefixtures("prices")
async def test_forward_fill_closes_a_missing_field_and_a_null_alike():
    """docs/frame/series.md "Fill the empty values"."""
    rows = await filled().sort("ticker", "day").to_list()
    assert series(rows, "A") == [10.0, 12.0, 12.0, 11.0, 11.0]
    assert series(rows, "B") == [100.0, 100.0, 100.0, 103.0]


@pytest.mark.usefixtures("prices")
async def test_backward_fill_takes_the_next_value_and_leaves_the_last_null():
    """docs/frame/series.md "Fill the empty values"."""
    rows = await (
        dense()
        .backward_fill("price", sort="day", partition_by="ticker")
        .sort("ticker", "day")
        .to_list()
    )
    assert series(rows, "A") == [10.0, 12.0, 11.0, 11.0, None]


@pytest.mark.usefixtures("prices")
async def test_fill_null_puts_a_fixed_value_in_every_gap():
    """docs/frame/series.md "Fill the empty values"."""
    rows = await dense().fill_null(price=0).sort("ticker", "day").to_list()
    assert series(rows, "A") == [10.0, 12.0, 0, 11.0, 0]


@pytest.mark.usefixtures("prices")
async def test_a_window_by_rows_and_by_days_differ_on_a_series_with_holes():
    """docs/frame/series.md "Windows by rows and by days"."""
    rows = await (
        Price.find()
        .frame()
        .filter(Price.ticker == "A")
        .with_columns(
            rows3=agg.Avg("price").over(sort="day", window=agg.Rows(-2, 0)),
            days3=agg.Avg("price").over(
                sort="day", window=agg.Range(-2, 0, unit="day")
            ),
        )
        .sort("day")
        .to_list()
    )
    assert [
        (row["day"].day, row["price"], row["rows3"], row["days3"])
        for row in rows
    ] == [
        (1, 10.0, 10.0, 10.0),
        (2, 12.0, 11.0, 11.0),
        (4, 11.0, 11.0, 11.5),
        (5, None, 11.5, 11.0),
    ]


@pytest.mark.usefixtures("prices")
async def test_the_average_of_the_last_three_days_on_the_filled_series():
    """docs/frame/series.md "Windows by rows and by days"."""
    rows = await (
        filled()
        .with_columns(
            m=agg.Avg("price").over(
                partition_by="ticker",
                sort="day",
                window=agg.Range(-2, 0, unit="day"),
            )
        )
        .sort("ticker", "day")
        .to_list()
    )
    assert series(rows, "A", "m") == pytest.approx(
        [10.0, 11.0, 11.33, 11.67, 11.33], abs=0.01
    )
    assert series(rows, "B", "m") == pytest.approx(
        [100.0, 100.0, 100.0, 101.0]
    )


@pytest.mark.usefixtures("prices")
async def test_the_change_from_the_day_before_is_null_on_the_first_row():
    """docs/frame/series.md "The change from the day before"."""
    rows = await (
        filled()
        .with_columns(
            prev=agg.Shift("price", -1).over(partition_by="ticker", sort="day")
        )
        .with_columns(
            change=agg.Col("price") - agg.Col("prev"),
            pct=(agg.Col("price") - agg.Col("prev")) / agg.Col("prev"),
        )
        .sort("ticker", "day")
        .to_list()
    )
    first = rows[0]
    assert (first["prev"], first["change"], first["pct"]) == (None, None, None)
    by_key = {(row["ticker"], row["day"].day): row for row in rows}
    assert by_key["A", 2]["change"] == 2.0
    assert by_key["A", 2]["pct"] == pytest.approx(0.2)
    assert by_key["A", 4]["change"] == -1.0
    assert by_key["A", 4]["pct"] == pytest.approx(-0.083, abs=0.001)
    assert by_key["B", 5]["change"] == 3.0
    assert by_key["B", 5]["pct"] == pytest.approx(0.03)


@pytest.mark.usefixtures("prices")
async def test_the_exponential_average_starts_at_the_first_row_of_each_partition():
    """docs/frame/series.md "Smoothing"."""
    rows = await (
        filled()
        .with_columns(
            ema=agg.ExpMovingAvg("price", alpha=0.5).over(
                sort="day", partition_by="ticker"
            )
        )
        .sort("ticker", "day")
        .to_list()
    )
    assert series(rows, "A", "ema") == pytest.approx(
        [10.0, 11.0, 11.5, 11.25, 11.125]
    )
    assert series(rows, "B", "ema") == pytest.approx(
        [100.0, 100.0, 100.0, 101.5]
    )


@pytest.mark.usefixtures("prices")
async def test_a_weekly_series_skips_a_null_and_weeks_start_on_sunday():
    """docs/frame/series.md "Weeks and months"."""
    rows = await (
        Price.find()
        .frame()
        .time_bucket(Price.day, "week")
        .agg(avg=agg.Avg("price"))
        .sort("bucket")
        .to_list()
    )
    assert rows == [{"bucket": march(1), "avg": 47.2}]


@pytest.mark.usefixtures("prices")
async def test_an_empty_week_is_added_by_densify_with_the_unit_week():
    """docs/frame/series.md "Weeks and months"."""
    await Price(ticker="A", day=march(20), price=1.0).insert()
    rows = await (
        Price.find()
        .frame()
        .time_bucket(Price.day, "week")
        .agg(avg=agg.Avg("price"))
        .densify("bucket", step=1, unit="week")
        .sort("bucket")
        .to_list()
    )
    assert [row["bucket"].day for row in rows] == [1, 8, 15]
    assert "avg" not in rows[1]


@pytest.mark.usefixtures("prices")
async def test_the_filled_series_goes_to_pandas_with_a_null_id_on_the_made_rows():
    """docs/frame/series.md "Hand the series to pandas or Polars"."""
    pytest.importorskip("pandas")
    table = await filled().sort("ticker", "day").to_pandas()
    assert len(table) == 9
    assert table["id"].isna().sum() == 3
    narrow = await (
        filled()
        .select("ticker", "day", "price")
        .sort("ticker", "day")
        .to_pandas()
    )
    assert list(narrow.columns) == ["id", "ticker", "day", "price"]
    assert narrow["id"].isna().sum() == 3
    without_id = await (
        filled()
        .select("ticker", "day", "price")
        .drop("_id")
        .sort("ticker", "day")
        .to_pandas()
    )
    assert list(without_id.columns) == ["ticker", "day", "price"]


@pytest.mark.usefixtures("prices")
async def test_a_window_before_the_fill_does_not_see_the_filled_values():
    """docs/frame/series.md "Things to know"."""
    window_first = await (
        dense()
        .with_columns(
            total=agg.Sum("price").over(
                partition_by="ticker", sort="day", window="running"
            )
        )
        .forward_fill("price", sort="day", partition_by="ticker")
        .sort("ticker", "day")
        .to_list()
    )
    assert series(window_first, "A", "total") == [10.0, 22.0, 22.0, 33.0, 33.0]
    fill_first = await (
        filled()
        .with_columns(
            total=agg.Sum("price").over(
                partition_by="ticker", sort="day", window="running"
            )
        )
        .sort("ticker", "day")
        .to_list()
    )
    assert series(fill_first, "A", "total") == [10.0, 22.0, 34.0, 45.0, 56.0]


@pytest.mark.usefixtures("prices")
async def test_a_given_range_gives_every_partition_the_same_days():
    """docs/frame/series.md "Things to know"."""
    rows = await (
        Price.find()
        .frame()
        .densify(
            "day",
            step=1,
            unit="day",
            partition_by="ticker",
            bounds=(march(1), march(5)),
        )
        .sort("ticker", "day")
        .to_list()
    )
    assert [row["day"].day for row in rows if row["ticker"] == "B"] == [
        1,
        2,
        3,
        4,
        5,
    ]


@pytest.mark.usefixtures("prices")
async def test_the_full_bounds_repeat_the_first_row_of_a_late_partition_on_mongodb_eight(
    database,
):
    """docs/frame/series.md "Things to know" (the server repeats the first
    existing row of a partition that starts later than the others, with the
    full bounds, from MongoDB 8.0; the page says it is the server)."""
    await require_server_version(database.client, (8, 0))
    rows = await (
        Price.find()
        .frame()
        .densify(
            "day",
            step=1,
            unit="day",
            partition_by="ticker",
            bounds="full",
        )
        .sort("ticker", "day")
        .to_list()
    )
    assert [row["day"].day for row in rows if row["ticker"] == "B"] == [
        1,
        2,
        2,
        3,
        4,
        5,
    ]


@pytest.mark.usefixtures("prices")
async def test_the_full_bounds_give_a_partition_that_starts_first_every_day():
    """docs/frame/series.md "Things to know"."""
    rows = await (
        Price.find()
        .frame()
        .densify(
            "day",
            step=1,
            unit="day",
            partition_by="ticker",
            bounds="full",
        )
        .sort("ticker", "day")
        .to_list()
    )
    assert [row["day"].day for row in rows if row["ticker"] == "A"] == [
        1,
        2,
        3,
        4,
        5,
    ]


@pytest.mark.usefixtures("prices")
async def test_a_range_window_over_an_id_is_refused_by_the_server():
    """docs/frame/series.md "Things to know"."""
    frame = (
        Price.find()
        .frame()
        .with_columns(
            n=agg.Sum("price").over(sort="_id", window=agg.Range(-1, 0))
        )
    )
    with pytest.raises(OperationFailure):
        await frame.to_list()


@pytest.mark.usefixtures("prices")
async def test_dates_without_a_unit_in_a_column_a_step_made_fail_in_mongodb():
    """docs/frame/series.md "Things to know": the type of a made column is not
    known when the step is written, so MongoDB decides."""
    frame = Price.find().frame().with_columns(when=agg.Col("day"))
    with pytest.raises(OperationFailure):
        await frame.densify("when", step=1).to_list()

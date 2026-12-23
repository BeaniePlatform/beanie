"""docs/frame/pandas-polars.md: every line of the table is a claim about a
result that a pandas habit would get wrong. One test for each line, with the
numbers the line names."""

import datetime

import pytest

from beanie import Document, agg
from tests.support.database import init, require_server_version

pytestmark = pytest.mark.contract


class Payment(Document):
    user: str
    amount: float | None = None
    placed: datetime.datetime | None = None
    reading: int | None = None


@pytest.fixture
async def database():
    async with init(Payment) as database:
        yield database


def at(day, hour=0, minute=0):
    return datetime.datetime(2026, 3, day, hour, minute)


async def put(*rows):
    await Payment.get_pymongo_collection().insert_many(list(rows))


def payments():
    return Payment.find().frame()


@pytest.mark.usefixtures("database")
async def test_first_and_last_keep_a_null_where_pandas_skips_it():
    """docs/frame/pandas-polars.md "Same word, other meaning" (First, Last)."""
    await put(
        {"user": "ann", "amount": None, "reading": 1},
        {"user": "ann", "amount": 5.0, "reading": 2},
        {"user": "ann", "amount": None, "reading": 3},
    )
    rows = await (
        payments()
        .sort("reading")
        .group_by("user")
        .agg(first=agg.First("amount"), last=agg.Last("amount"))
        .to_list()
    )
    assert rows == [{"user": "ann", "first": None, "last": None}]


@pytest.mark.usefixtures("database")
async def test_std_divides_by_n_minus_one_and_std_pop_by_n():
    """docs/frame/pandas-polars.md "Same word, other meaning" (Std, StdPop)."""
    await put(*[{"user": "ann", "amount": value} for value in (2.0, 4.0, 6.0)])
    rows = await (
        payments()
        .group_by("user")
        .agg(sample=agg.Std("amount"), population=agg.StdPop("amount"))
        .to_list()
    )
    assert rows[0]["sample"] == pytest.approx(2.0)
    assert rows[0]["population"] == pytest.approx((8 / 3) ** 0.5)


@pytest.mark.usefixtures("database")
async def test_a_week_starts_on_sunday_in_time_bucket_and_in_date_trunc():
    """docs/frame/pandas-polars.md "Same word, other meaning" (A week)."""
    for day in (1, 7, 8):
        await put({"user": "ann", "amount": 1.0, "placed": at(day)})
    buckets = await (
        payments()
        .time_bucket(Payment.placed, "week")
        .agg(n=agg.Count())
        .sort("bucket")
        .to_list()
    )
    assert buckets == [{"bucket": at(1), "n": 2}, {"bucket": at(8), "n": 1}]
    truncated = await (
        payments()
        .with_columns(week=agg.DateTrunc(Payment.placed, "week"))
        .sort("placed")
        .select("week")
        .to_list()
    )
    assert [row["week"] for row in truncated] == [at(1), at(1), at(8)]


@pytest.mark.usefixtures("database")
async def test_weekday_counts_monday_as_one_and_sunday_as_seven():
    """docs/frame/pandas-polars.md "Same word, other meaning" (Weekday)."""
    await put(
        {"user": "monday", "placed": at(2)},
        {"user": "sunday", "placed": at(1)},
    )
    rows = await (
        payments()
        .with_columns(weekday=agg.Weekday(Payment.placed))
        .select("user", "weekday")
        .sort("user")
        .to_list()
    )
    assert [(row["user"], row["weekday"]) for row in rows] == [
        ("monday", 1),
        ("sunday", 7),
    ]


@pytest.mark.usefixtures("database")
async def test_the_median_of_an_even_count_is_the_mean_of_the_middle_two():
    """docs/frame/pandas-polars.md "Same word, other meaning" (Median)."""
    await put(*[{"user": "ann", "amount": float(v)} for v in (47, 48, 49, 50)])
    median = await (
        payments().group_by().agg(median=agg.Median("amount")).value()
    )
    assert median == 48.5


@pytest.mark.usefixtures("database")
async def test_an_approximate_median_answers_one_of_the_values(database):
    """docs/frame/pandas-polars.md "Same word, other meaning" (Median)."""
    await require_server_version(database.client, (7, 0))
    await put(*[{"user": "ann", "amount": float(v)} for v in (47, 48, 49, 50)])
    median = await (
        payments()
        .group_by()
        .agg(median=agg.Median("amount", approximate=True))
        .value()
    )
    assert median in {47.0, 48.0, 49.0, 50.0}


@pytest.mark.usefixtures("database")
async def test_a_quantile_answers_a_value_of_the_data_where_pandas_interpolates(
    database,
):
    """docs/frame/pandas-polars.md "Same word, other meaning" (Quantile)."""
    await require_server_version(database.client, (7, 0))
    await put(*[{"user": "ann", "amount": float(v)} for v in (1, 2, 3, 4)])
    quantile = await (
        payments().group_by().agg(q=agg.Quantile("amount", 0.5)).value()
    )
    assert quantile == 2.0


@pytest.mark.usefixtures("database")
async def test_rank_skips_a_place_after_a_tie_and_dense_rank_does_not():
    """docs/frame/pandas-polars.md "Same word, other meaning" (Rank)."""
    await put(*[{"user": f"u{v}", "amount": float(v)} for v in (1, 1, 2)])
    rows = await (
        payments()
        .with_columns(
            rank=agg.Rank().over(sort="amount"),
            dense=agg.DenseRank().over(sort="amount"),
        )
        .sort("amount")
        .select("rank", "dense")
        .to_list()
    )
    assert [(row["rank"], row["dense"]) for row in rows] == [
        (1, 1),
        (1, 1),
        (3, 2),
    ]


@pytest.mark.usefixtures("database")
async def test_rename_takes_the_old_name_and_select_the_new_one():
    """docs/frame/pandas-polars.md "Same word, other meaning" (rename)."""
    await put({"user": "ann", "amount": 5.0})
    renamed = await payments().rename(amount="total").select("total").to_list()
    assert [row["total"] for row in renamed] == [5.0]
    selected = await payments().select(total=Payment.amount).to_list()
    assert [row["total"] for row in selected] == [5.0]


@pytest.mark.usefixtures("database")
async def test_a_running_max_min_and_sum_skip_a_null_row():
    """docs/frame/pandas-polars.md "Same word, other meaning" (A running Max)."""
    await put(
        {"user": "ann", "amount": 3.0, "reading": 1},
        {"user": "ann", "amount": None, "reading": 2},
        {"user": "ann", "amount": 5.0, "reading": 3},
    )
    rows = await (
        payments()
        .with_columns(
            high=agg.Max("amount").over(sort="reading", window="running"),
            low=agg.Min("amount").over(sort="reading", window="running"),
            total=agg.Sum("amount").over(sort="reading", window="running"),
        )
        .sort("reading")
        .select("high", "low", "total")
        .to_list()
    )
    assert [(row["high"], row["low"], row["total"]) for row in rows] == [
        (3.0, 3.0, 3.0),
        (3.0, 3.0, 3.0),
        (5.0, 3.0, 8.0),
    ]


@pytest.mark.usefixtures("database")
async def test_the_sum_of_a_window_over_no_rows_is_zero_not_null():
    """docs/frame/pandas-polars.md "Same word, other meaning" (A window over no rows)."""
    await put(
        *[{"user": "ann", "amount": 2.0, "reading": v} for v in (1, 2, 3)]
    )
    rows = await (
        payments()
        .with_columns(
            before=agg.Sum("amount").over(
                sort="reading", window=agg.Rows(-3, -1)
            )
        )
        .sort("reading")
        .select("before")
        .to_list()
    )
    assert [row["before"] for row in rows] == [0, 2.0, 4.0]


@pytest.mark.usefixtures("database")
async def test_date_diff_counts_the_boundaries_between_two_dates():
    """docs/frame/pandas-polars.md "Same word, other meaning" (DateDiff)."""
    await put({"user": "ann", "placed": at(2, 23, 30)})
    rows = await (
        payments()
        .with_columns(days=agg.DateDiff(Payment.placed, at(3, 0, 30), "day"))
        .select("days")
        .to_list()
    )
    assert [row["days"] for row in rows] == [1]


@pytest.mark.usefixtures("database")
async def test_count_counts_rows_and_count_distinct_counts_a_null_as_a_value():
    """docs/frame/pandas-polars.md "Same word, other meaning" (count of a field)."""
    await put(
        {"user": "ann", "amount": None},
        {"user": "ann", "amount": 1.0},
        {"user": "ann", "amount": 1.0},
        {"user": "ann"},
    )
    rows = await (
        payments()
        .group_by("user")
        .agg(rows=agg.Count(), different=agg.CountDistinct("amount"))
        .to_list()
    )
    assert rows == [{"user": "ann", "rows": 4, "different": 2}]

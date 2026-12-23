"""docs/frame/patterns.md: every pattern of the page, run on the data of the
page, with the output the page prints."""

import datetime

import pytest

from beanie import Document, agg
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Sale(Document):
    region: str
    product: str
    day: datetime.datetime
    amount: float
    qty: int


class Event(Document):
    user: str
    at: datetime.datetime


class Login(Document):
    user: str
    day: datetime.datetime


class Reading(Document):
    sensor: str
    day: datetime.datetime
    value: float | None = None


class Rate(Document):
    region: str
    valid_from: datetime.datetime
    rate: float


def march(day, hour=0, minute=0):
    return datetime.datetime(2026, 3, day, hour, minute)


@pytest.fixture
async def database():
    async with init(Sale, Event, Login, Reading, Rate) as database:
        yield database


@pytest.fixture
async def sales(database):
    for region, product, day, amount, qty in [
        ("north", "tea", 1, 10, 1),
        ("north", "tea", 2, 20, 2),
        ("north", "coffee", 4, 30, 3),
        ("north", "tea", 9, 40, 1),
        ("south", "coffee", 1, 5, 2),
        ("south", "tea", 3, 15, 1),
        ("south", "coffee", 10, 25, 4),
        ("south", "cocoa", 11, 35, 1),
    ]:
        await Sale(
            region=region,
            product=product,
            day=march(day),
            amount=amount,
            qty=qty,
        ).insert()


@pytest.fixture
async def events(database):
    for user, hour, minute in [
        ("ann", 10, 0),
        ("ann", 10, 20),
        ("ann", 12, 0),
        ("ann", 12, 10),
        ("bob", 9, 0),
        ("bob", 9, 5),
    ]:
        await Event(user=user, at=march(2, hour, minute)).insert()


@pytest.fixture
async def logins(database):
    for user, month, day in [
        ("ann", 1, 5),
        ("ann", 2, 10),
        ("ann", 3, 1),
        ("ann", 3, 2),
        ("ann", 3, 3),
        ("ann", 3, 5),
        ("ann", 3, 6),
        ("bob", 1, 20),
        ("bob", 3, 2),
        ("bob", 3, 4),
        ("cat", 2, 2),
        ("cat", 2, 20),
    ]:
        await Login(
            user=user, day=datetime.datetime(2026, month, day)
        ).insert()


@pytest.fixture
async def readings(database):
    for sensor, day, value in [
        ("s1", 1, 10.0),
        ("s1", 2, None),
        ("s1", 3, None),
        ("s1", 4, 40.0),
        ("s2", 1, 100.0),
        ("s2", 2, None),
        ("s2", 3, 120.0),
    ]:
        await Reading(sensor=sensor, day=march(day), value=value).insert()


@pytest.fixture
async def rates(database):
    for region, day, rate in [
        ("north", 1, 1.0),
        ("north", 5, 1.1),
        ("south", 1, 2.0),
        ("south", 10, 2.2),
    ]:
        await Rate(region=region, valid_from=march(day), rate=rate).insert()


@pytest.mark.usefixtures("sales")
async def test_the_weighted_mean_of_each_region():
    """docs/frame/patterns.md "The weighted mean"."""
    rows = await (
        Frame(Sale)
        .with_columns(weighted=agg.Col("amount") * agg.Col("qty"))
        .group_by("region")
        .agg(top=agg.Sum("weighted"), weight=agg.Sum("qty"))
        .with_columns(mean=agg.Col("top") / agg.Col("weight"))
        .select("region", "mean")
        .sort("region")
        .to_list()
    )
    assert rows == [
        {"region": "north", "mean": 25.714285714285715},
        {"region": "south", "mean": 20.0},
    ]


@pytest.mark.usefixtures("sales")
async def test_a_week_starts_on_sunday_and_can_be_moved_to_monday():
    """docs/frame/patterns.md "A week that starts on Monday"."""
    sunday = await (
        Frame(Sale)
        .time_bucket("day", "week")
        .agg(total=agg.Sum("amount"))
        .sort("bucket")
        .to_list()
    )
    assert sunday[0]["bucket"] == datetime.datetime(2026, 3, 1)
    rows = await (
        Frame(Sale)
        .with_columns(
            week=agg.DateAdd(
                agg.DateTrunc(agg.DateAdd("day", -1, "day"), "week"), 1, "day"
            )
        )
        .group_by("week")
        .agg(total=agg.Sum("amount"))
        .sort("week")
        .to_list()
    )
    assert rows == [
        {"week": datetime.datetime(2026, 2, 23), "total": 15.0},
        {"week": datetime.datetime(2026, 3, 2), "total": 65.0},
        {"week": datetime.datetime(2026, 3, 9), "total": 100.0},
    ]


@pytest.mark.usefixtures("events")
async def test_a_new_session_starts_after_a_pause_of_thirty_minutes():
    """docs/frame/patterns.md "Sessions: a new session after a pause"."""
    gap = 30 * 60 * 1000
    rows = await (
        Frame(Event)
        .with_columns(
            before=agg.Shift("at", -1).over(partition_by="user", sort="at")
        )
        .with_columns(
            new=agg.When(
                agg.IsNull("before"),
                1,
                agg.When((agg.Col("at") - agg.Col("before")) > gap, 1, 0),
            )
        )
        .with_columns(
            session=agg.Sum("new").over(
                partition_by="user", sort="at", window="running"
            )
        )
        .group_by("user", "session")
        .agg(events=agg.Count())
        .sort("user", "session")
        .to_list()
    )
    assert rows == [
        {"user": "ann", "session": 1, "events": 2},
        {"user": "ann", "session": 2, "events": 2},
        {"user": "bob", "session": 1, "events": 2},
    ]


@pytest.mark.usefixtures("logins")
async def test_the_longest_streak_of_days_in_a_row():
    """docs/frame/patterns.md "The longest streak of days in a row"."""
    start = datetime.datetime(2026, 1, 1)
    rows = await (
        Frame(Login)
        .unique("user", "day")
        .with_columns(number=agg.DateDiff(start, "day", "day"))
        .with_columns(
            row=agg.RowNumber().over(partition_by="user", sort="day")
        )
        .with_columns(run=agg.Col("number") - agg.Col("row"))
        .group_by("user", "run")
        .agg(days=agg.Count())
        .group_by("user")
        .agg(longest=agg.Max("days"))
        .sort("user")
        .to_list()
    )
    assert rows == [
        {"user": "ann", "longest": 3},
        {"user": "bob", "longest": 1},
        {"user": "cat", "longest": 1},
    ]


@pytest.mark.usefixtures("logins")
async def test_a_user_who_logs_in_twice_on_one_day_counts_the_day_once():
    """docs/frame/patterns.md "The longest streak of days in a row"."""
    await Login(user="cat", day=datetime.datetime(2026, 2, 20)).insert()
    rows = await (
        Frame(Login)
        .filter(Login.user == "cat")
        .unique("user", "day")
        .count()
        .value()
    )
    assert rows == 2


@pytest.mark.usefixtures("sales")
async def test_the_top_two_products_and_the_rest_as_other():
    """docs/frame/patterns.md "The top n and the rest as "other""."""
    rows = await (
        Frame(Sale)
        .group_by("product")
        .agg(total=agg.Sum("amount"))
        .with_columns(place=agg.Rank().over(sort="-total"))
        .with_columns(
            label=agg.When(agg.Col("place") <= 2, agg.Col("product"), "other")
        )
        .group_by("label")
        .agg(total=agg.Sum("total"))
        .sort("-total")
        .to_list()
    )
    assert rows == [
        {"label": "tea", "total": 85.0},
        {"label": "coffee", "total": 60.0},
        {"label": "other", "total": 35.0},
    ]


@pytest.mark.usefixtures("logins")
async def test_cohorts_and_retention_by_the_month_of_the_first_login():
    """docs/frame/patterns.md "Cohorts and retention"."""
    rows = await (
        Frame(Login)
        .with_columns(
            first=agg.Min("day").over(partition_by="user", window="all")
        )
        .with_columns(
            cohort=agg.DateTrunc(agg.Col("first"), "month"),
            months=agg.DateDiff(
                agg.DateTrunc(agg.Col("first"), "month"),
                agg.Col("day"),
                "month",
            ),
        )
        .group_by("cohort", "months")
        .agg(users=agg.CountDistinct("user"))
        .sort("cohort", "months")
        .to_list()
    )
    assert rows == [
        {"cohort": datetime.datetime(2026, 1, 1), "months": 0, "users": 2},
        {"cohort": datetime.datetime(2026, 1, 1), "months": 1, "users": 1},
        {"cohort": datetime.datetime(2026, 1, 1), "months": 2, "users": 2},
        {"cohort": datetime.datetime(2026, 2, 1), "months": 0, "users": 1},
    ]


def interpolated():
    return (
        Frame(Reading)
        .with_columns(
            before=agg.Col("value"),
            after=agg.Col("value"),
            before_day=agg.When(agg.NotNull("value"), agg.Col("day"), None),
            after_day=agg.When(agg.NotNull("value"), agg.Col("day"), None),
        )
        .forward_fill(
            "before", "before_day", sort="day", partition_by="sensor"
        )
        .backward_fill("after", "after_day", sort="day", partition_by="sensor")
        .with_columns(
            filled=agg.When(
                agg.NotNull("value"),
                agg.Col("value"),
                agg.Col("before")
                + (agg.Col("after") - agg.Col("before"))
                * (agg.Col("day") - agg.Col("before_day"))
                / (agg.Col("after_day") - agg.Col("before_day")),
            )
        )
        .select("sensor", "day", "filled")
        .sort("sensor", "day")
    )


@pytest.mark.usefixtures("readings")
async def test_a_missing_value_between_two_known_values_is_on_the_line():
    """docs/frame/patterns.md "Interpolation inside a group"."""
    rows = await interpolated().to_list()
    assert [(row["sensor"], row["filled"]) for row in rows] == [
        ("s1", 10.0),
        ("s1", 20.0),
        ("s1", 30.0),
        ("s1", 40.0),
        ("s2", 100.0),
        ("s2", 110.0),
        ("s2", 120.0),
    ]


@pytest.mark.usefixtures("readings")
async def test_a_missing_value_at_the_end_of_a_series_stays_missing():
    """docs/frame/patterns.md "Interpolation inside a group"."""
    await Reading(sensor="s3", day=march(1), value=None).insert()
    await Reading(sensor="s3", day=march(2), value=5.0).insert()
    rows = await interpolated().to_list()
    assert [row.get("filled") for row in rows if row["sensor"] == "s3"] == [
        None,
        5.0,
    ]


@pytest.mark.usefixtures("sales")
async def test_a_sample_of_two_rows_from_each_group():
    """docs/frame/patterns.md "A sample of n rows from each group"."""
    rows = await (
        Frame(Sale)
        .with_columns(random=agg.Op("$rand"))
        .with_columns(
            place=agg.RowNumber().over(partition_by="region", sort="random")
        )
        .filter(agg.Col("place") <= 2)
        .group_by("region")
        .agg(rows=agg.Count())
        .sort("region")
        .to_list()
    )
    assert rows == [
        {"region": "north", "rows": 2},
        {"region": "south", "rows": 2},
    ]


@pytest.mark.usefixtures("sales")
async def test_a_quartile_label_for_each_row():
    """docs/frame/patterns.md "A quartile label for each row"."""
    rows = await (
        Frame(Sale)
        .with_columns(
            place=agg.RowNumber().over(sort="amount"),
            rows=agg.Count().over(window="all"),
        )
        .with_columns(
            quartile=agg.Ceil(agg.Col("place") * 4 / agg.Col("rows"))
        )
        .select("amount", "quartile")
        .sort("amount")
        .to_list()
    )
    assert [(row["amount"], row["quartile"]) for row in rows] == [
        (5, 1),
        (10, 1),
        (15, 2),
        (20, 2),
        (25, 3),
        (30, 3),
        (35, 4),
        (40, 4),
    ]


@pytest.mark.usefixtures("sales", "rates")
async def test_the_rate_that_was_valid_on_the_day_of_each_sale():
    """docs/frame/patterns.md "The value that was valid on a date (as-of join)"."""
    rows = await (
        Frame(Sale, links=False)
        .join(Rate, left_on="region", right_on="region", as_="r")
        .filter(agg.Col("r.valid_from") <= agg.Col("day"))
        .sort("-r.valid_from")
        .unique("_id", keep="first")
        .select("region", "day", rate=agg.Col("r.rate"))
        .sort("region", "day")
        .to_list()
    )
    assert [(row["region"], row["day"].day, row["rate"]) for row in rows] == [
        ("north", 1, 1.0),
        ("north", 2, 1.0),
        ("north", 4, 1.0),
        ("north", 9, 1.1),
        ("south", 1, 2.0),
        ("south", 3, 2.0),
        ("south", 10, 2.2),
        ("south", 11, 2.2),
    ]


@pytest.mark.usefixtures("sales")
async def test_a_sale_with_no_rate_before_its_day_is_dropped():
    """docs/frame/patterns.md "The value that was valid on a date (as-of join)"."""
    await Rate(region="north", valid_from=march(3), rate=1.0).insert()
    rows = await (
        Frame(Sale, links=False)
        .join(Rate, left_on="region", right_on="region", as_="r")
        .filter(agg.Col("r.valid_from") <= agg.Col("day"))
        .sort("-r.valid_from")
        .unique("_id", keep="first")
        .filter(Sale.region == "north")
        .select("day")
        .sort("day")
        .to_list()
    )
    assert [row["day"].day for row in rows] == [4, 9]


def values_in_one_text():
    return (
        Frame(Sale)
        .sort("day")
        .group_by("region")
        .agg(items=agg.Push("product"))
        .with_columns(
            products=agg.Op(
                "$reduce",
                {
                    "input": "$items",
                    "initialValue": "",
                    "in": {
                        "$concat": [
                            "$$value",
                            {"$cond": [{"$eq": ["$$value", ""]}, "", ", "]},
                            "$$this",
                        ]
                    },
                },
            )
        )
        .select("region", "products")
        .sort("region")
    )


@pytest.mark.usefixtures("sales")
async def test_the_values_of_a_group_in_one_text():
    """docs/frame/patterns.md "The values of a group in one text"."""
    rows = await values_in_one_text().to_list()
    assert rows == [
        {"region": "north", "products": "tea, tea, coffee, tea"},
        {"region": "south", "products": "coffee, tea, coffee, cocoa"},
    ]


@pytest.mark.usefixtures("sales")
async def test_a_null_in_the_list_makes_the_whole_text_null():
    """docs/frame/patterns.md "The values of a group in one text"."""
    await Sale.get_pymongo_collection().insert_one(
        {
            "region": "north",
            "product": None,
            "day": march(20),
            "amount": 1.0,
            "qty": 1,
        }
    )
    rows = await values_in_one_text().to_list()
    assert rows[0]["products"] is None

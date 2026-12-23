"""The options of the functions of `beanie.agg` that the other tests of the
page do not run: a time zone, a value for a text that is not a date or a null,
a list or a dictionary as a default value, a one-sided `Clip`, `Op` with a
literal, and the arguments that are refused when the function is written
(docs/frame/columns.md "Functions", docs/frame/errors.md "Your own operators")."""

import datetime

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Booking(Document):
    guest: str
    arrival: datetime.datetime | None = None
    written: str | None = None
    nights: int = 1
    extras: list[str] | None = None


@pytest.fixture
async def database():
    async with init(Booking) as database:
        yield database


@pytest.fixture
async def bookings(database):
    await Booking.insert_many(
        [
            Booking(
                guest="Alice",
                arrival=datetime.datetime(2025, 3, 30, 23, 30),
                written="2025-03-30",
                nights=9,
                extras=["bed"],
            ),
            Booking(guest="Bob", written="not a date", nights=2),
            Booking(guest="Carol", written=None, nights=-3),
        ]
    )


async def column(frame, name):
    rows = await frame.to_list()
    return {row["guest"]: row[name] for row in rows}


@pytest.mark.usefixtures("bookings")
async def test_a_time_zone_moves_the_day_of_format_date_and_date_add():
    frame = Frame(Booking).filter({"guest": "Alice"})
    formatted = frame.with_columns(
        day=agg.FormatDate("arrival", timezone="Asia/Tokyo")
    )
    assert await column(formatted, "day") == {"Alice": "2025-03-31"}
    moved = frame.with_columns(
        later=agg.DateAdd("arrival", 1, "day", timezone="Asia/Tokyo")
    )
    assert await column(moved, "later") == {
        "Alice": datetime.datetime(2025, 3, 31, 23, 30)
    }


@pytest.mark.usefixtures("bookings")
async def test_parse_date_takes_a_time_zone_a_value_for_a_bad_text_and_for_null():
    frame = Frame(Booking).with_columns(
        parsed=agg.ParseDate(
            "written",
            format="%Y-%m-%d",
            timezone="Asia/Tokyo",
            on_error="bad",
            on_null="none",
        )
    )
    assert await column(frame, "parsed") == {
        "Alice": datetime.datetime(2025, 3, 29, 15, 0),
        "Bob": "bad",
        "Carol": "none",
    }


@pytest.mark.usefixtures("bookings")
async def test_a_list_or_a_dictionary_is_a_default_value_of_coalesce():
    listed = Frame(Booking).with_columns(
        extras_or=agg.Coalesce("extras", ["none"])
    )
    assert await column(listed, "extras_or") == {
        "Alice": ["bed"],
        "Bob": ["none"],
        "Carol": ["none"],
    }
    mapped = Frame(Booking).with_columns(
        extras_or=agg.Coalesce("extras", {"kind": "none"})
    )
    assert await column(mapped, "extras_or") == {
        "Alice": ["bed"],
        "Bob": {"kind": "none"},
        "Carol": {"kind": "none"},
    }


@pytest.mark.usefixtures("bookings")
async def test_clip_with_only_a_high_keeps_the_low_values():
    frame = Frame(Booking).with_columns(shown=agg.Clip("nights", high=5))
    assert await column(frame, "shown") == {"Alice": 5, "Bob": 2, "Carol": -3}


@pytest.mark.usefixtures("bookings")
async def test_op_literal_keeps_a_text_that_starts_with_a_dollar():
    frame = Frame(Booking).with_columns(price=agg.Op("$literal", "$5"))
    assert await column(frame, "price") == {
        "Alice": "$5",
        "Bob": "$5",
        "Carol": "$5",
    }


def test_op_literal_takes_exactly_one_value():
    for values in ((), (1, 2)):
        with pytest.raises(QueryError) as caught:
            agg.Op("$literal", *values)
        assert str(caught.value) == (
            f"$literal takes exactly one value, got {len(values)}"
        )
        assert caught.value.beanie_hint == (
            "Write Op('$literal', value) with one value; the text is kept "
            "as written, also a text that starts with '$'."
        )


def test_concat_without_a_part_is_refused():
    with pytest.raises(QueryError) as caught:
        agg.Concat()
    assert str(caught.value) == "Concat needs at least one part"
    assert caught.value.beanie_hint == (
        "Give at least one part: a text, a model field or an expression."
    )


def test_col_refuses_a_variable():
    with pytest.raises(QueryError) as caught:
        agg.Col("$$ROOT")
    assert str(caught.value) == (
        "Col takes the name of a column, got the variable '$$ROOT'"
    )
    assert caught.value.beanie_hint == (
        "Give the name of a column; for a whole row or another variable use "
        "Op with the variable written out."
    )


@pytest.mark.parametrize(
    "build,argument",
    [
        (lambda: agg.Contains("guest", 3), "pattern"),
        (lambda: agg.StartsWith("guest", None), "prefix"),
        (lambda: agg.EndsWith("guest", 3.5), "suffix"),
    ],
    ids=["contains", "starts with", "ends with"],
)
def test_a_pattern_that_is_not_text_is_refused_when_it_is_written(
    build, argument
):
    with pytest.raises(QueryError) as caught:
        build()
    assert str(caught.value).startswith(f"{argument} must be text, got ")
    assert caught.value.beanie_hint == (
        f'Pass text for {argument}, for example {argument}="abc".'
    )


def test_a_timezone_that_is_not_text_is_refused_when_it_is_written():
    for build in (
        lambda: agg.DateAdd("arrival", 1, "day", timezone=3),
        lambda: agg.FormatDate("arrival", timezone=3),
        lambda: agg.ParseDate("written", timezone=3),
    ):
        with pytest.raises(QueryError) as caught:
            build()
        assert str(caught.value) == "timezone must be text, got int"
        assert caught.value.beanie_hint == "Give timezone as a plain string."

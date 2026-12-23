"""The sort and the window of `.over(...)` are checked when the call is
written: a sort field without a name, a direction that is not 1 or -1, a plain
number where a field goes, a window of no rows or of no known kind. A `+` sign
and a pair of numbers are read (docs/frame/series.md "Windows", docs/frame/
errors.md "Windows")."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Sale(Document):
    day: int
    price: float


@pytest.fixture
async def database():
    async with init(Sale) as database:
        yield database


DIRECTION = (
    "a sort tuple is (field, direction) with a direction of 1 or -1 (or "
    "SortDirection), got "
)


@pytest.mark.parametrize("sort", ["-", "", "+"])
def test_a_sort_field_without_a_name_is_refused(sort):
    with pytest.raises(QueryError) as caught:
        agg.Sum("price").over(sort=sort)
    assert str(caught.value) == f"a sort field has no name: {sort!r}"
    assert caught.value.beanie_hint == (
        'Write the field, for example "-price" or "region".'
    )


@pytest.mark.parametrize(
    "sort",
    [("day", 2), [("day", -1, 3)], ("day", True)],
    ids=["direction 2", "three parts", "direction is a bool"],
)
def test_a_sort_tuple_that_is_not_a_field_and_a_direction_is_refused(sort):
    with pytest.raises(QueryError) as caught:
        agg.Sum("price").over(sort=sort)
    assert str(caught.value).startswith(DIRECTION)
    assert caught.value.beanie_hint == (
        'Example: ("price", 1) or ("price", -1).'
    )


def test_a_sort_that_is_a_number_is_refused():
    with pytest.raises(QueryError) as caught:
        agg.Sum("price").over(sort=[3])
    assert str(caught.value) == (
        "sort takes a field name, '+field', '-field', a model field or "
        "(field, direction), got a int"
    )
    assert caught.value.beanie_hint == (
        'Example: sort="-price" or sort=("price", -1).'
    )


@pytest.mark.parametrize(
    "sort,sort_by",
    [
        ("+day", {"day": 1}),
        ("day", {"day": 1}),
        (("day", 1), {"day": 1}),
        (("day", -1), {"day": -1}),
        ("-day", {"day": -1}),
    ],
)
def test_a_plus_sign_and_a_direction_tuple_are_read_as_a_sort(
    database, sort, sort_by
):
    frame = Frame(Sale).with_columns(
        running=agg.Sum("price").over(sort=sort, window="running")
    )
    window = frame.get_aggregation_pipeline()[0]["$setWindowFields"]
    assert window["sortBy"] == sort_by


@pytest.mark.parametrize("window", [0, -2])
def test_a_window_of_no_rows_is_refused(window):
    with pytest.raises(QueryError) as caught:
        agg.Sum("price").over(sort="day", window=window)
    assert str(caught.value) == (
        "a window of the last n rows needs n of 1 or more"
    )
    assert caught.value.beanie_hint == "Example: window=3 for the last 3 rows."


@pytest.mark.parametrize("window", ["weekly", True, (1, 2, 3), 2.5])
def test_a_window_of_no_known_kind_is_refused(window):
    with pytest.raises(QueryError) as caught:
        agg.Sum("price").over(sort="day", window=window)
    assert str(caught.value) == (
        'window is "running", "all", a number of rows, a pair like (-2, 0), '
        'agg.Rows(-2, 0) or agg.Range(-7, 0, unit="day")'
    )
    assert caught.value.beanie_hint == (
        'Example: .over(window="running") or .over(window=agg.Rows(-2, 0)).'
    )


def test_a_pair_of_numbers_is_a_window_of_rows():
    pair = agg.Sum("price").over(sort="day", window=(-2, 0))
    rows = agg.Sum("price").over(sort="day", window=agg.Rows(-2, 0))
    assert pair.compile() == rows.compile()


@pytest.mark.parametrize("by", ["x", True, 1.5])
def test_shift_by_something_that_is_not_a_whole_number_is_refused(by):
    with pytest.raises(QueryError) as caught:
        agg.Shift("price", by=by)
    assert str(caught.value) == (
        f"by is a whole number of rows (-1 is the row before), got {by!r}"
    )
    assert caught.value.beanie_hint == "Example: Shift(Order.price, by=-1)."


def test_a_quantile_of_an_empty_list_is_refused():
    with pytest.raises(QueryError) as caught:
        agg.Quantile("price", [])
    assert str(caught.value) == (
        "q needs at least one number between 0 and 1, got an empty list"
    )
    assert caught.value.beanie_hint == (
        "Example: q=0.5 for the median, or q=[0.25, 0.75]."
    )

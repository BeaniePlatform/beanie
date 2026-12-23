"""A step that cannot work is refused when it is written, before the database
is asked (docs/frame/errors.md, the first sentence of the page): a window value
in `fill_null`, a unit that does not fit the type of the field in `densify`."""

import datetime

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Reading(Document):
    day: datetime.datetime
    value: float


@pytest.fixture
async def database():
    async with init(Reading) as database:
        yield database


@pytest.mark.usefixtures("database")
def test_a_window_value_in_fill_null_is_refused_when_it_is_written():
    """docs/frame/errors.md "A window inside another window, or in a step with no place for one"."""
    with pytest.raises(QueryError, match="cannot be used in this step"):
        Frame(Reading).fill_null(
            value=agg.Avg(Reading.value).over(window="all")
        )


@pytest.mark.usefixtures("database")
def test_a_date_field_without_a_unit_is_refused_by_densify_when_it_is_written():
    """docs/frame/series.md "Things to know"."""
    with pytest.raises(QueryError) as caught:
        Frame(Reading).densify(Reading.day, step=1)
    assert str(caught.value) == "'day' is a date field, densify needs a unit"
    assert caught.value.beanie_hint == (
        "Give unit='day' (or another unit): densify('day', step=1, unit='day')."
    )


@pytest.mark.usefixtures("database")
def test_a_number_field_with_a_unit_is_refused_by_densify_when_it_is_written():
    """docs/frame/series.md "Things to know"."""
    with pytest.raises(QueryError) as caught:
        Frame(Reading).densify(Reading.value, step=1, unit="day")
    assert str(caught.value) == (
        "'value' is a number field, a unit is only for dates"
    )
    assert caught.value.beanie_hint == (
        "Leave unit out: densify('value', step=1)."
    )

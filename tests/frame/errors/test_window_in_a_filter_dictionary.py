"""A window value in a filter dictionary is accepted only in an `$expr` that the
server accepts (top level, or inside `$and`, `$or`, `$nor`); anywhere else it
would be compared as text and is refused (docs/frame/errors.md "A window
inside another window")."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Windowed(Document):
    price: int = 0


@pytest.fixture
async def database():
    async with init(Windowed) as database:
        yield database


def window():
    return agg.Sum("price").over(window="all")


def test_a_window_in_a_top_level_expr_is_accepted(database):
    frame = Frame(Windowed).filter({"$expr": {"$gt": ["$price", window()]}})
    assert "$setWindowFields" in str(frame.get_aggregation_pipeline())


def test_a_window_in_an_expr_inside_and_is_accepted(database):
    frame = Frame(Windowed).filter(
        {"$and": [{"$expr": {"$gt": ["$price", window()]}}]}
    )
    assert "$setWindowFields" in str(frame.get_aggregation_pipeline())


def test_a_window_in_an_expr_under_a_field_is_refused_with_a_hint(database):
    with pytest.raises(QueryError, match="inside"):
        Frame(Windowed).filter({"price": {"$expr": window()}})


def test_a_window_in_an_expr_under_in_is_refused(database):
    with pytest.raises(QueryError):
        Frame(Windowed).filter({"price": {"$in": [{"$expr": window()}]}})


def test_a_window_in_a_dictionary_filter_outside_expr_is_refused(database):
    with pytest.raises(QueryError, match=r"\$expr"):
        Frame(Windowed).filter(
            {"price": {"$gt": agg.Avg(Windowed.price).over(window="all")}}
        )


def test_a_window_in_a_list_of_a_dictionary_filter_is_refused(database):
    value = agg.Avg(Windowed.price).over(window="all")
    with pytest.raises(QueryError, match=r"\$expr"):
        Frame(Windowed).filter({"$and": [{"price": {"$gt": value}}]})

"""A filter written without the parentheses that `&` and `|` need is refused
with a hint that shows the way out (docs/frame/errors.md)."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Order(Document):
    num: float = 0.0
    other_num: float = 0.0


@pytest.fixture
async def database():
    async with init(Order) as database:
        yield database


def test_a_missing_parenthesis_in_a_frame_filter_is_refused(database):
    with pytest.raises(QueryError, match="parentheses"):
        Order.find().frame().filter(Order.num > 1 & Order.other_num < 5)


def test_the_or_form_without_parentheses_is_refused_too(database):
    with pytest.raises(QueryError, match="parentheses"):
        Order.find().frame().filter(Order.num > 1 | Order.other_num < 5)


def test_the_hint_shows_the_way_out(database):
    with pytest.raises(QueryError) as caught:
        Order.find().frame().filter(Order.num > 1 & Order.other_num < 5)
    assert "(Product.price > 1) & (Product.stock < 5)" in str(caught.value)

"""Wrong input of a Frame step is a `QueryError` with a hint at the call, not a
bare error or a stage the server refuses later (docs/frame/errors.md)."""

from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class WrongInput(Document):
    name: str
    price: int = 0


@pytest.fixture
async def database():
    async with init(WrongInput) as database:
        yield database


def _frame() -> Frame:
    return Frame(WrongInput)


def test_a_facet_branch_that_stops_at_group_by_says_agg(database):
    with pytest.raises(QueryError, match=r"\.agg\("):
        _frame().facet(a=lambda branch: branch.group_by("name"))


def test_a_facet_branch_that_stops_at_bucket_says_agg(database):
    with pytest.raises(QueryError, match=r"\.agg\("):
        _frame().facet(a=lambda branch: branch.bucket("price", auto=2))


def test_a_facet_branch_that_returns_nothing_is_refused(database):
    with pytest.raises(QueryError, match="returns"):
        _frame().facet(a=lambda branch: None)


def test_a_facet_branch_that_is_not_callable_is_refused(database):
    branches: dict[str, Any] = {"a": 5}
    with pytest.raises(QueryError, match="function"):
        _frame().facet(**branches)


def test_tail_after_a_sort_by_a_meta_value_asks_to_sort_again(database):
    frame = _frame().raw_stage({"$sort": {"s": {"$meta": "textScore"}}})
    with pytest.raises(QueryError, match="sort again"):
        frame.tail(2)


def test_a_raw_stage_with_two_keys_is_refused(database):
    with pytest.raises(QueryError, match="one"):
        _frame().sort("name").raw_stage({"$limit": 1, "$skip": 1})


def test_a_raw_stage_that_is_not_a_mapping_is_refused(database):
    stage: Any = [{"$limit": 1}]
    with pytest.raises(QueryError, match="mapping"):
        _frame().raw_stage(stage)


def test_a_raw_stage_key_without_a_dollar_is_refused(database):
    with pytest.raises(QueryError, match=r"\$"):
        _frame().raw_stage({"limit": 1})


def test_a_filter_key_that_is_not_text_is_refused(database):
    query: Any = {1: 2}
    with pytest.raises(QueryError, match="text"):
        _frame().filter(query)


def test_a_filter_written_as_text_is_refused(database):
    query: Any = "price > 5"
    with pytest.raises(QueryError, match="mapping"):
        _frame().filter(query)


def test_a_filter_that_is_a_number_is_refused(database):
    query: Any = 5
    with pytest.raises(QueryError, match="mapping"):
        _frame().filter(query)


def test_the_accepted_filters_still_work(database):
    frame = _frame().filter({"price": {"$gt": 1}}, WrongInput.price < 9)
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"$and": [{"price": {"$gt": 1}}, {"price": {"$lt": 9}}]}}
    ]


@pytest.mark.parametrize("flag", [True, False])
def test_a_bool_is_not_a_filter(database, flag):
    # a bool made `{"$match": True}`, which the server refuses;
    # it is the result of comparing two plain values, not a condition
    with pytest.raises(QueryError):
        _frame().filter(flag)


def test_a_frame_error_is_caught_as_value_error_and_type_error(database):
    for kind in (ValueError, TypeError, BeanieError, QueryError):
        with pytest.raises(kind):
            _frame().group_by("statuss")

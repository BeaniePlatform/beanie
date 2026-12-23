"""A Frame holds a copy of what the caller gives and gives out a copy of its
stages (docs/frame/index.md "See the pipeline": a query is immutable). A change
of the dict after `filter(...)`, or of the list that `get_aggregation_pipeline()`
returned, does not reach the Frame."""

import pytest

from beanie import Document, agg
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class KeepRow(Document):
    amount: int


@pytest.fixture
async def database():
    async with init(KeepRow) as database:
        yield database


def test_a_change_of_the_filter_dict_does_not_reach_the_frame(
    database,
) -> None:
    condition = {"amount": {"$gt": 0}}
    frame = Frame(KeepRow).filter(condition)
    before = frame.get_aggregation_pipeline()

    condition["amount"]["$gt"] = 7

    assert frame.get_aggregation_pipeline() == before
    assert before == [{"$match": {"amount": {"$gt": 0}}}]


def test_a_change_inside_a_nested_filter_does_not_reach_the_frame(
    database,
) -> None:
    parts = [{"amount": {"$gt": 0}}, {"amount": {"$lt": 9}}]
    frame = Frame(KeepRow).filter({"$and": parts})

    parts[0]["amount"]["$gt"] = 5
    parts.append({"amount": 3})

    assert frame.get_aggregation_pipeline() == [
        {"$match": {"$and": [{"amount": {"$gt": 0}}, {"amount": {"$lt": 9}}]}}
    ]


def test_a_change_of_the_returned_stages_does_not_reach_the_frame(
    database,
) -> None:
    frame = Frame(KeepRow).filter({"amount": {"$gt": 0}}).select("amount")
    expected = frame.get_aggregation_pipeline()
    pipeline = frame.get_aggregation_pipeline()

    pipeline[-1]["$project"]["added"] = 1
    pipeline.append({"$limit": 1})

    assert frame.get_aggregation_pipeline() == expected
    assert "added" not in expected[-1]["$project"]


def test_two_calls_give_independent_pipelines(database) -> None:
    frame = Frame(KeepRow).filter({"amount": {"$gt": 0}}).select("amount")
    first = frame.get_aggregation_pipeline()
    second = frame.get_aggregation_pipeline()

    assert first == second
    assert first is not second
    assert first[0] is not second[0]


def test_a_change_of_the_expression_after_filter_does_not_reach_the_frame(
    database,
) -> None:
    condition = agg.Col("amount") > 1
    frame = Frame(KeepRow).filter(condition)
    before = frame.get_aggregation_pipeline()

    condition.expr["$gt"][1] = 9

    assert frame.get_aggregation_pipeline() == before
    assert before == [{"$match": {"$expr": {"$gt": ["$amount", 1]}}}]

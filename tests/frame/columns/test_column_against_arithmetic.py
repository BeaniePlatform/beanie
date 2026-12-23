"""A field compared with arithmetic of fields is a comparison of columns
(docs/frame/columns.md "filter"): `Reading.num > Reading.other_num * 0.5` is
built like the comparison of two fields, in the query operator, in a Frame
filter and inside `And`, and it finds the same rows in a Frame and in `find`.

Pipeline shapes are compared as plain data (a field object compares equal to
anything), so a stage is turned into json first."""

import json
import operator

import pytest

from beanie import Document
from beanie.operators import And
from tests.support.database import init

pytestmark = pytest.mark.feature


class Reading(Document):
    text: str = ""
    num: float = 0.0
    other_num: float = 0.0


@pytest.fixture
async def database():
    async with init(Reading) as database:
        yield database


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


HALF = {"$multiply": ["$other_num", 0.5]}


@pytest.mark.parametrize(
    "compare,symbol",
    [
        (operator.gt, "$gt"),
        (operator.ge, "$gte"),
        (operator.lt, "$lt"),
        (operator.le, "$lte"),
        (operator.eq, "$eq"),
        (operator.ne, "$ne"),
    ],
)
def test_a_field_against_arithmetic_is_a_column_comparison(
    database, compare, symbol
):
    query = compare(Reading.num, Reading.other_num * 0.5).query
    assert json.loads(json.dumps(dict(query))) == {
        "$expr": {symbol: ["$num", HALF]}
    }


def test_the_frame_filter_takes_it(database):
    frame = (
        Reading.find().frame().filter(Reading.num > Reading.other_num * 0.5)
    )
    assert stages(frame) == [{"$match": {"$expr": {"$gt": ["$num", HALF]}}}]


def test_arithmetic_of_fields_against_a_field_still_works(database):
    frame = (
        Reading.find().frame().filter(Reading.other_num * 0.5 < Reading.num)
    )
    assert stages(frame) == [{"$match": {"$expr": {"$lt": [HALF, "$num"]}}}]


def test_two_comparisons_with_an_and_operator_in_a_filter_are_one_match(
    database,
):
    frame = (
        Reading.find()
        .frame()
        .filter(
            Reading.num > Reading.other_num * 0.5,
            Reading.other_num > 0,
        )
    )
    assert stages(frame) == [
        {
            "$match": {
                "$and": [
                    {"$expr": {"$gt": ["$num", HALF]}},
                    {"other_num": {"$gt": 0}},
                ]
            }
        }
    ]


def test_the_and_function_takes_a_column_comparison(database):
    parts = And(
        Reading.num > Reading.other_num * 0.5, Reading.other_num > 0
    ).query["$and"]
    assert [dict(part) for part in parts] == [
        {"$expr": {"$gt": ["$num", HALF]}},
        {"other_num": {"$gt": 0}},
    ]


async def test_it_returns_the_right_rows(database):
    await Reading.insert_many(
        [
            Reading(text="a", num=10, other_num=10),  # 10 > 5
            Reading(text="b", num=5, other_num=10),  # 5 > 5 is false
            Reading(text="c", num=6, other_num=10),  # 6 > 5
            Reading(text="d", num=1, other_num=10),
        ]
    )
    rows = await (
        Reading.find()
        .frame()
        .filter(Reading.num > Reading.other_num * 0.5)
        .select("text")
        .sort("text")
        .to_list()
    )
    assert [row["text"] for row in rows] == ["a", "c"]
    found = await Reading.find(Reading.num > Reading.other_num * 0.5).count()
    assert found == 2

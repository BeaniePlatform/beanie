"""Comparison query operators (`Eq`, `NE`, `GT`, `GTE`, `LT`, `LTE`, `In`,
`NotIn`): infix and class forms, field-to-field expressions, and real MongoDB
execution."""

import operator

import pytest

from beanie import Document
from beanie.operators import GT, GTE, LT, LTE, NE, Eq, In, NotIn
from tests.support.database import init

pytestmark = pytest.mark.feature


class Parcel(Document):
    code: str
    weight: int = 0
    limit: int = 0
    tiers: list[int] = []


@pytest.fixture
async def database():
    async with init(Parcel) as database:
        yield database


@pytest.mark.parametrize(
    "infix_op, operator_cls, expected",
    [
        pytest.param(operator.eq, Eq, {"weight": 42}, id="eq"),
        pytest.param(operator.ne, NE, {"weight": {"$ne": 42}}, id="ne"),
        pytest.param(operator.gt, GT, {"weight": {"$gt": 42}}, id="gt"),
        pytest.param(operator.ge, GTE, {"weight": {"$gte": 42}}, id="gte"),
        pytest.param(operator.lt, LT, {"weight": {"$lt": 42}}, id="lt"),
        pytest.param(operator.le, LTE, {"weight": {"$lte": 42}}, id="lte"),
    ],
)
def test_scalar_comparison_operators_compile_in_all_forms(
    infix_op, operator_cls, expected, database
):
    assert infix_op(Parcel.weight, 42) == expected
    assert operator_cls(Parcel.weight, 42) == expected
    assert operator_cls("weight", 42) == expected


@pytest.mark.parametrize(
    "operator_cls, mongo_op",
    [
        pytest.param(In, "$in", id="in"),
        pytest.param(NotIn, "$nin", id="not-in"),
    ],
)
def test_list_membership_operators_compile_for_field_and_raw_name(
    operator_cls, mongo_op, database
):
    values = [10, 20, 30]
    expected = {"weight": {mongo_op: values}}
    assert operator_cls(Parcel.weight, values) == expected
    assert operator_cls("weight", values) == expected


def test_not_in_with_two_fields_compiles_expr_not_in(database):
    query = NotIn(Parcel.weight, Parcel.limit)
    assert query == {"$expr": {"$not": [{"$in": ["$weight", "$limit"]}]}}


async def test_in_and_not_in_field_to_array_query_real_parcels(database):
    await Parcel.insert_many(
        [
            Parcel(code="empty_tiers", weight=10, tiers=[]),
            Parcel(code="matched_tier", weight=20, tiers=[10, 20, 30]),
            Parcel(code="missed_tier", weight=15, tiers=[10, 20, 30]),
        ]
    )

    matched = await Parcel.find(In(Parcel.weight, Parcel.tiers)).to_list()
    assert [doc.code for doc in matched] == ["matched_tier"]

    unmatched = await Parcel.find(NotIn(Parcel.weight, Parcel.tiers)).to_list()
    assert sorted(doc.code for doc in unmatched) == [
        "empty_tiers",
        "missed_tier",
    ]

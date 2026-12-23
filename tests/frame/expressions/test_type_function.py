"""`agg.Type(f)` gives the BSON type name of a value (docs/frame/columns.md
"Functions")."""

import json

import pytest

from beanie import Document, agg
from beanie.agg import Count
from tests.support.database import init

pytestmark = pytest.mark.feature


class Mixed(Document):
    amount: float | str | None = None


@pytest.fixture
async def database():
    async with init(Mixed) as database:
        yield database


def test_type_is_the_type_operator_of_a_field():
    assert json.loads(json.dumps(agg.Type("amount").expr)) == {
        "$type": "$amount"
    }


def test_type_is_a_name_of_the_agg_namespace():
    assert "Type" in agg.__all__


@pytest.fixture
async def rows(database):
    await Mixed.get_pymongo_collection().insert_many(
        [{"amount": 1.5}, {"amount": 2.5}, {"amount": "x"}, {}]
    )


async def test_a_group_by_the_type_counts_each_type(rows):
    found = await (
        Mixed.find()
        .frame()
        .group_by(type=agg.Type(Mixed.amount))
        .agg(count=Count())
        .sort("-count", "type")
        .to_list()
    )
    assert found == [
        {"type": "double", "count": 2},
        {"type": "missing", "count": 1},
        {"type": "string", "count": 1},
    ]

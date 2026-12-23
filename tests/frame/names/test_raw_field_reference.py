"""A field written as `agg.FieldRef("path")` belongs to no model: an
expression made from it is read as a plain path and is not held to the model of
the Frame (docs/frame/errors.md "Names")."""

import pytest

from beanie import Document, agg
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Stall(Document):
    fruit: str
    price: float


@pytest.fixture
async def database():
    async with init(Stall) as database:
        yield database


async def test_a_raw_reference_in_an_expression_is_a_plain_path(database):
    await Stall(fruit="fig", price=4.0).insert()
    frame = Frame(Stall).with_columns(double=agg.FieldRef("price") * 2)
    assert frame.get_aggregation_pipeline() == [
        {"$set": {"double": {"$multiply": ["$price", 2]}}}
    ]
    rows = await frame.to_list()
    assert [row["double"] for row in rows] == [8.0]

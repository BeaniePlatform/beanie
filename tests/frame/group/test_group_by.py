"""`group_by(...).agg(...)` (docs/frame/group.md "Group", "Group by several
fields", docs/frame/errors.md "Group keys"): the `$group` and `$project` stages
it builds, the rows it gives and how the keys are named."""

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tally(Document):
    """`increment` is the number i of the row, `integer` is i // 3."""

    increment: int
    integer: int
    string: str
    const: str = "TEST"


class BuyerPart(BaseModel):
    country: str
    tier: str


class OrderLinePart(BaseModel):
    sku: str
    qty: int
    price: float


class Order(Document):
    customer: BuyerPart
    items: list[OrderLinePart]


@pytest.fixture
async def database():
    async with init(Tally, Order) as database:
        yield database


@pytest.fixture
async def counted(database):
    for number in range(10):
        await Tally(
            increment=number,
            integer=number // 3,
            string=f"test_{number // 3}",
        ).insert()


async def test_group_by_one_field_gives_one_row_per_value(counted):
    frame = (
        Tally.find(Tally.increment >= 4)
        .frame()
        .group_by(Tally.string)
        .agg(total=agg.Sum(Tally.integer), count=agg.Count())
        .sort("-total")
    )
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": {"$gte": 4}}},
        {
            "$group": {
                "_id": {"string": "$string"},
                "total": {"$sum": "$integer"},
                "count": {"$sum": 1},
            }
        },
        {
            "$project": {
                "_id": 0,
                "string": "$_id.string",
                "total": "$total",
                "count": "$count",
            }
        },
        {"$sort": {"total": -1}},
    ]
    result = await frame.to_list()
    assert {"string": "test_2", "total": 6, "count": 3} in result
    assert {"string": "test_1", "total": 2, "count": 2} in result
    assert {"string": "test_3", "total": 3, "count": 1} in result
    assert result[0]["string"] == "test_2"


async def test_group_by_several_fields_gives_one_row_per_combination(counted):
    frame = (
        Tally.find(Tally.increment >= 4)
        .frame()
        .group_by(Tally.string, Tally.const)
        .agg(total=agg.Sum(Tally.integer))
    )
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": {"$gte": 4}}},
        {
            "$group": {
                "_id": {"string": "$string", "const": "$const"},
                "total": {"$sum": "$integer"},
            }
        },
        {
            "$project": {
                "_id": 0,
                "string": "$_id.string",
                "const": "$_id.const",
                "total": "$total",
            }
        },
    ]
    result = await frame.to_list()
    assert {"string": "test_2", "const": "TEST", "total": 6} in result


def test_group_by_names_a_path_key_by_its_last_segment(database):
    frame = Order.find().frame().group_by(Order.items.sku)
    stage = frame.agg(n=agg.Count()).get_aggregation_pipeline()
    assert stage[0]["$group"]["_id"] == {"sku": "$items.sku"}
    assert stage[1]["$project"]["sku"] == "$_id.sku"


def test_group_by_takes_a_name_for_a_key(database):
    frame = Order.find().frame().group_by(item=Order.items.sku)
    stage = frame.agg(n=agg.Count()).get_aggregation_pipeline()
    assert stage[0]["$group"]["_id"] == {"item": "$items.sku"}


def test_group_by_refuses_two_keys_with_one_name(database):
    with pytest.raises(ValueError, match="name one of them"):
        Order.find().frame().raw_stage({"$match": {}}).group_by(
            "a.country", "b.country"
        )


def test_group_by_lets_an_alias_resolve_the_clash(database):
    frame = (
        Order.find()
        .frame()
        .raw_stage({"$match": {}})
        .group_by("a.country", other="b.country")
    )
    stage = frame.agg(n=agg.Count()).get_aggregation_pipeline()
    assert set(stage[1]["$group"]["_id"]) == {"country", "other"}


def test_a_result_cannot_take_the_name_of_a_key(database):
    with pytest.raises(ValueError, match="used twice"):
        Order.find().frame().raw_stage({"$match": {}}).group_by("a.sku").agg(
            sku=agg.Count()
        )

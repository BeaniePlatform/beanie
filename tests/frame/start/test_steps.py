"""The first steps of a Frame on a find query (docs/frame/index.md "Start a
Frame", docs/frame/columns.md "filter", "select", "with_columns", "sort, skip
and limit", docs/frame/reference.md "From find to Frame" and "Raw stages"): the
pipeline each step builds and the rows it gives."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tally(Document):
    """`increment` is the number i of the row, `integer` is i // 3."""

    increment: int
    integer: int
    string: str
    const: str = "TEST"


class Product(Document):
    name: str
    price: float


@pytest.fixture
async def database():
    async with init(Tally, Product) as database:
        yield database


@pytest.fixture
async def counted(database):
    for number in range(10):
        await Tally(
            increment=number,
            integer=number // 3,
            string=f"test_{number // 3}",
        ).insert()


async def test_a_filter_keeps_the_rows_that_match(counted):
    frame = Tally.find().frame().filter(Tally.increment >= 4)
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": {"$gte": 4}}}
    ]
    result = await frame.to_list()
    assert len(result) == 6


async def test_two_filter_calls_are_joined_with_and(counted):
    frame = (
        Tally.find()
        .frame()
        .filter(Tally.increment >= 4)
        .filter(Tally.increment <= 6)
    )
    assert frame.get_aggregation_pipeline() == [
        {
            "$match": {
                "$and": [
                    {"increment": {"$gte": 4}},
                    {"increment": {"$lte": 6}},
                ]
            }
        }
    ]
    result = await frame.to_list()
    assert len(result) == 3


async def test_the_filter_of_the_find_query_comes_first(counted):
    frame = (
        Tally.find(Tally.increment >= 4).frame().filter(Tally.increment <= 6)
    )
    assert frame.get_aggregation_pipeline() == [
        {
            "$match": {
                "$and": [
                    {"increment": {"$gte": 4}},
                    {"increment": {"$lte": 6}},
                ]
            }
        }
    ]
    result = await frame.to_list()
    assert len(result) == 3


async def test_select_keeps_the_named_fields(counted):
    frame = (
        Tally.find(Tally.increment == 4)
        .frame()
        .select(Tally.string, Tally.integer)
    )
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": 4}},
        {"$project": {"string": 1, "integer": 1}},
    ]
    result = await frame.to_list()
    assert len(result) == 1
    assert result[0]["string"] == "test_1"
    assert result[0]["integer"] == 1


async def test_with_columns_adds_computed_fields_and_keeps_the_rest(counted):
    frame = (
        Tally.find(Tally.increment == 4)
        .frame()
        .with_columns(
            doubled=Tally.integer * 2,
            label="flat",
            copy=Tally.string,
        )
    )
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": 4}},
        {
            "$set": {
                "doubled": {"$multiply": ["$integer", 2]},
                "label": "flat",
                "copy": "$string",
            }
        },
    ]
    result = await frame.to_list()
    assert result[0]["doubled"] == 2
    assert result[0]["label"] == "flat"
    assert result[0]["copy"] == "test_1"


def test_sort_takes_a_field_with_a_sign_or_a_direction(database):
    frame = Tally.find().frame().sort(-Tally.integer, "+string").limit(5)
    assert frame.get_aggregation_pipeline() == [
        {"$sort": {"integer": -1, "string": 1}},
        {"$limit": 5},
    ]


def test_a_step_adds_its_stage_after_the_stages_of_the_frame_it_was_called_on(
    database,
):
    frame = Tally.find(Tally.increment >= 4).frame().limit(5)
    cloned = frame.limit(10)
    assert cloned is not frame
    assert frame.get_aggregation_pipeline() == [
        {"$match": {"increment": {"$gte": 4}}},
        {"$limit": 5},
    ]
    assert cloned.get_aggregation_pipeline() == [
        {"$match": {"increment": {"$gte": 4}}},
        {"$limit": 5},
        {"$limit": 10},
    ]


def test_head_is_another_name_for_limit(database):
    by_head = Tally.find().frame().head(3).get_aggregation_pipeline()
    by_limit = Tally.find().frame().limit(3).get_aggregation_pipeline()
    assert by_head == by_limit == [{"$limit": 3}]


async def test_a_raw_stage_goes_to_the_database_as_written(counted):
    frame = Tally.find().frame().raw_stage({"$count": "total"})
    assert frame.get_aggregation_pipeline() == [{"$count": "total"}]
    result = await frame.to_list()
    assert result == [{"total": 10}]


def test_drop_removes_fields(database):
    frame = Product.find().frame().drop(Product.name, "price")
    assert frame.get_aggregation_pipeline() == [{"$unset": ["name", "price"]}]
    with pytest.raises(ValueError, match="at least one"):
        Product.find().frame().drop()

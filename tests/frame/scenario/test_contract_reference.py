"""docs/frame/reference.md: the claims of the page that are not a method row
(the limits, raw stages, from find to Frame) and the names that are listed as
another name for a method."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.contract


class Product(Document):
    name: str
    price: float
    qty: int = 0


class NameAndPrice(BaseModel):
    name: str
    price: float


@pytest.fixture
async def stock():
    async with init(Product) as database:
        for name, price, qty in [
            ("Tony's", 5.0, 10),
            ("Milka", 3.0, 0),
            ("Cola", 2.0, 50),
            ("Ham", 15.0, 4),
            ("Steak", 25.0, 2),
        ]:
            await Product(name=name, price=price, qty=qty).insert()
        yield database


@pytest.mark.usefixtures("stock")
def test_a_model_has_no_frame_method():
    """docs/frame/reference.md "Limits"."""
    with pytest.raises(AttributeError):
        Product.frame()


@pytest.mark.usefixtures("stock")
async def test_a_frame_starts_from_a_find_query_or_from_the_model():
    """docs/frame/reference.md "Limits"."""
    from_find = await Product.find().frame().sort("name").to_list()
    from_model = await Frame(Product).sort("name").to_list()
    assert from_find == from_model
    assert len(from_find) == 5


@pytest.mark.usefixtures("stock")
async def test_a_frame_cannot_be_iterated_with_async_for():
    """docs/frame/reference.md "Limits"."""
    with pytest.raises(TypeError):
        async for _row in Product.find().frame():
            pass


@pytest.mark.usefixtures("stock")
async def test_rows_are_dictionaries_unless_a_projection_model_is_given():
    """docs/frame/reference.md "Limits"."""
    rows = await Product.find().frame().select("name", "price").to_list()
    assert all(isinstance(row, dict) for row in rows)
    objects = await (
        Product.find()
        .frame(projection_model=NameAndPrice)
        .select("name", "price")
        .sort("name")
        .to_list()
    )
    assert objects[0] == NameAndPrice(name="Cola", price=2.0)


@pytest.mark.usefixtures("stock")
def test_head_is_another_name_for_limit_and_distinct_for_unique():
    """docs/frame/reference.md "Methods"."""
    assert (
        Product.find().frame().head(2).get_aggregation_pipeline()
        == Product.find().frame().limit(2).get_aggregation_pipeline()
    )
    assert (
        Product.find().frame().distinct("qty").get_aggregation_pipeline()
        == Product.find().frame().unique("qty").get_aggregation_pipeline()
    )


@pytest.mark.usefixtures("stock")
async def test_union_is_another_name_for_concat():
    """docs/frame/reference.md "Methods"."""
    by_union = await Frame(Product).union(Frame(Product)).count().value()
    by_concat = await Frame(Product).concat(Frame(Product)).count().value()
    assert by_union == by_concat == 10


@pytest.mark.usefixtures("stock")
async def test_a_raw_stage_runs_in_the_place_where_it_is_chained():
    """docs/frame/reference.md "Raw stages"."""
    rows = await (
        Product.find()
        .frame()
        .raw_stage({"$sample": {"size": 2}})
        .select("name")
        .to_list()
    )
    assert len(rows) == 2


@pytest.mark.usefixtures("stock")
def test_a_raw_stage_ends_the_current_filter_so_the_next_filter_starts_a_new_match():
    """docs/frame/reference.md "Raw stages"."""
    stages = (
        Product.find()
        .frame()
        .filter({"qty": {"$gt": 1}})
        .raw_stage({"$sample": {"size": 2}})
        .filter({"price": {"$gt": 1}})
        .get_aggregation_pipeline()
    )
    assert [list(stage)[0] for stage in stages] == [
        "$match",
        "$sample",
        "$match",
    ]


@pytest.mark.usefixtures("stock")
def test_a_stage_that_writes_is_refused_with_a_message_that_names_aggregate():
    """docs/frame/reference.md "Raw stages"."""
    with pytest.raises(QueryError) as caught:
        Product.find().frame().raw_stage({"$out": "copy"})
    assert str(caught.value) == (
        "$out writes data and is not allowed in raw_stage; "
        "use aggregate() for it"
    )


@pytest.mark.usefixtures("stock")
@pytest.mark.parametrize(
    "stage",
    [
        {"$merge": {"into": "copy"}},
        {
            "$addFields": {
                "x": {"$function": {"body": "", "args": [], "lang": "js"}}
            }
        },
        {"$lookup": {"from": "x", "pipeline": [{"$out": "copy"}], "as": "y"}},
        {"$unionWith": {"coll": "x", "pipeline": [{"$merge": "copy"}]}},
        {"$facet": {"a": [{"$out": "copy"}]}},
    ],
    ids=["merge", "function", "lookup", "unionWith", "facet"],
)
def test_writing_and_javascript_are_refused_also_inside_a_sub_pipeline(stage):
    """docs/frame/reference.md "Raw stages"."""
    with pytest.raises(QueryError):
        Product.find().frame().raw_stage(stage)


@pytest.mark.usefixtures("stock")
async def test_the_limit_of_the_find_query_comes_before_the_steps_that_follow():
    """docs/frame/reference.md "From find to Frame"."""
    rows = await (
        Product.find(Product.qty > 0)
        .sort("-price")
        .limit(3)
        .frame()
        .select("name", "price")
        .to_list()
    )
    assert [(row["name"], row["price"]) for row in rows] == [
        ("Steak", 25.0),
        ("Ham", 15.0),
        ("Tony's", 5.0),
    ]
    resorted = await (
        Product.find(Product.qty > 0)
        .sort("-price")
        .limit(3)
        .frame()
        .sort("price")
        .select("name")
        .to_list()
    )
    assert [row["name"] for row in resorted] == ["Tony's", "Ham", "Steak"]

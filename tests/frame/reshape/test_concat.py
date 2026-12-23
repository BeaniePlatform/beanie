"""`concat` (and its alias `union`) adds the rows of a model, a Frame with its
steps or a collection by name (docs/frame/reshape.md "concat")."""

import json

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


class Supplier(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Product, Supplier) as database:
        yield database


@pytest.fixture
async def stock(database):
    await Product(name="Ham", category="meat", price=4.0).insert()
    await Product(name="Tony", category="choc", price=2.0).insert()
    await Product(name="Choc", category="choc", price=3.0).insert()
    await Product(name="Dup", category="choc", price=3.0).insert()
    await Supplier(name="Acme").insert()


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def products():
    return Product.find().frame()


def test_concat_adds_the_rows_of_a_model(database):
    frame = products().concat(Supplier)
    assert stages(frame) == [
        {"$unionWith": Supplier.beanie_model.collection_name}
    ]


def test_concat_adds_a_frame_with_its_steps(database):
    other = Product.find(Product.price > 2).frame().limit(5)
    frame = products().concat(other)
    assert stages(frame) == [
        {
            "$unionWith": {
                "coll": Product.beanie_model.collection_name,
                "pipeline": [
                    {"$match": {"price": {"$gt": 2}}},
                    {"$limit": 5},
                ],
            }
        }
    ]


def test_concat_refuses_what_is_not_a_model_or_a_frame(database):
    with pytest.raises(QueryError, match="concat"):
        products().concat(42)


def test_concat_takes_a_collection_by_name_and_union_is_its_alias(database):
    assert stages(products().concat("archive")) == [{"$unionWith": "archive"}]
    assert stages(products().union("archive")) == stages(
        products().concat("archive")
    )
    assert stages(products().union(Supplier)) == [
        {"$unionWith": Supplier.beanie_model.collection_name}
    ]


async def test_concat_adds_the_rows_of_a_model_and_a_frame(stock):
    rows = await products().concat(Supplier).count("n").to_list()
    assert rows == [{"n": 5}]
    other = Product.find(Product.category == "choc").frame()
    rows = await (
        products()
        .filter(Product.category == "meat")
        .concat(other)
        .group_by("category")
        .agg(n=agg.Count())
        .sort("category")
        .to_list()
    )
    assert rows == [{"category": "choc", "n": 3}, {"category": "meat", "n": 1}]

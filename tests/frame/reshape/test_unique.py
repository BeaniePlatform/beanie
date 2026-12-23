"""`unique` keeps one whole row per key, the first or the last of the order
(docs/frame/reshape.md "unique")."""

import json

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


@pytest.fixture
async def stock(database):
    await Product(name="Ham", category="meat", price=4.0).insert()
    await Product(name="Tony", category="choc", price=2.0).insert()
    await Product(name="Choc", category="choc", price=3.0).insert()
    await Product(name="Dup", category="choc", price=3.0).insert()


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def products():
    return Product.find().frame()


def test_unique_by_fields_keeps_whole_rows(database):
    frame = products().unique(Product.category)
    assert stages(frame) == [
        {
            "$group": {
                "_id": {"category": "$category"},
                "row": {"$first": "$$ROOT"},
            }
        },
        {"$replaceWith": "$row"},
    ]


def test_unique_keeps_the_last_row_of_several_fields(database):
    frame = products().unique("category", "supplier_id", keep="last")
    group = stages(frame)[0]["$group"]
    assert group["_id"] == {
        "category": "$category",
        "supplier_id": "$supplier_id",
    }
    assert group["row"] == {"$last": "$$ROOT"}


def test_unique_without_fields_compares_whole_documents(database):
    group = stages(products().unique())[0]["$group"]
    assert group["_id"] == "$$ROOT"


def test_distinct_is_another_name_of_unique(database):
    assert products().distinct is not None
    assert stages(products().distinct("category")) == stages(
        products().unique("category")
    )


def test_unique_refuses_a_wrong_keep_and_a_name_clash(database):
    with pytest.raises(QueryError, match="keep"):
        products().unique("category", keep="middle")
    with pytest.raises(QueryError, match="named"):
        products().raw_stage({"$match": {}}).unique("a.country", "b.country")


async def test_unique_keeps_one_row_per_key(stock):
    rows = await products().unique("category").to_list()
    assert sorted(r["category"] for r in rows) == ["choc", "meat"]
    assert all("name" in r for r in rows)
    rows = await products().unique("category", "price").to_list()
    assert len(rows) == 3


async def test_unique_keeps_the_first_row_of_the_order(stock):
    rows = (
        await products()
        .sort("name")
        .unique("category")
        .sort("category")
        .to_list()
    )
    assert [r["name"] for r in rows] == ["Choc", "Ham"]
    rows = await (
        products()
        .sort("name")
        .unique("category", keep="last")
        .sort("category")
        .to_list()
    )
    assert [r["name"] for r in rows] == ["Tony", "Ham"]


async def test_unique_of_whole_documents_drops_equal_rows(stock):
    await Product(name="Ham", category="meat", price=4.0).insert()
    count = await products().drop("_id").unique().count("n").to_list()
    assert count == [{"n": 4}]

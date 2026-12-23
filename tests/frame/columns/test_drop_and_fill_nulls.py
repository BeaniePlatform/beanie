"""`drop_nulls` keeps the rows that have a value, `fill_null` replaces a null
(docs/frame/columns.md "rename, drop_nulls and fill_null")."""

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


def test_drop_nulls_keeps_rows_with_a_value(database):
    frame = products().drop_nulls(Product.supplier_id, "name")
    assert stages(frame) == [
        {
            "$match": {
                "$and": [
                    {"supplier_id": {"$ne": None}},
                    {"name": {"$ne": None}},
                ]
            }
        }
    ]


def test_drop_nulls_needs_a_field(database):
    with pytest.raises(QueryError, match="at least one"):
        products().drop_nulls()


def test_fill_null_replaces_a_null_with_the_value(database):
    frame = products().fill_null(
        supplier_id="none", price=0, name=Product.category
    )
    assert stages(frame) == [
        {
            "$set": {
                "supplier_id": {"$ifNull": ["$supplier_id", "none"]},
                "price": {"$ifNull": ["$price", 0]},
                "name": {"$ifNull": ["$name", "$category"]},
            }
        }
    ]


def test_fill_null_text_that_starts_with_a_dollar_is_text(database):
    frame = products().fill_null(name="$x")
    assert stages(frame)[0]["$set"]["name"] == {
        "$ifNull": ["$name", {"$literal": "$x"}]
    }


def test_fill_null_needs_a_field(database):
    with pytest.raises(QueryError, match="at least one"):
        products().fill_null()


async def test_drop_nulls_and_fill_null_change_the_rows(stock):
    # No row has a supplier, so nothing is left.
    assert await products().drop_nulls("supplier_id").to_list() == []
    rows = await (
        products().fill_null(supplier_id="nobody").sort("name").to_list()
    )
    assert {r["supplier_id"] for r in rows} == {"nobody"}

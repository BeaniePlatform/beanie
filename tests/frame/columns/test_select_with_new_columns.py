"""`select` takes new columns as keywords, computed from fields or functions
(docs/frame/columns.md "select")."""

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


def test_select_adds_a_new_column(database):
    frame = products().select(
        "name", amount=Product.price, tax=Product.price * 0.2
    )
    assert stages(frame) == [
        {
            "$project": {
                "name": 1,
                "amount": "$price",
                "tax": {"$multiply": ["$price", 0.2]},
            }
        }
    ]


def test_select_takes_a_function_as_a_column(database):
    frame = products().select(shout=agg.Upper(Product.name))
    assert stages(frame) == [{"$project": {"shout": {"$toUpper": "$name"}}}]


def test_select_needs_a_field(database):
    with pytest.raises(QueryError, match="at least one"):
        products().select()


async def test_select_gives_the_new_columns_on_the_rows(stock):
    rows = await (
        products()
        .select("name", amount=Product.price, loud=agg.Upper("name"))
        .sort("name")
        .to_list()
    )
    assert rows[0]["name"] == "Choc"
    assert rows[0]["amount"] == pytest.approx(3.0)
    assert rows[0]["loud"] == "CHOC"

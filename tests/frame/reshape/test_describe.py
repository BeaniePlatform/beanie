"""`describe` gives one row of statistics per column (docs/frame/reshape.md
"describe")."""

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


def test_describe_builds_one_group_of_statistics(database):
    frame = products().describe(Product.price)
    pipeline = stages(frame)
    group = pipeline[0]["$group"]
    assert group["_id"] is None
    assert group["c0_count"] == {
        "$sum": {"$cond": [{"$gt": ["$price", None]}, 1, 0]}
    }
    assert group["c0_nulls"] == {
        "$sum": {"$cond": [{"$gt": ["$price", None]}, 0, 1]}
    }
    assert group["c0_mean"] == {"$avg": "$price"}
    assert group["c0_std"] == {"$stdDevSamp": "$price"}
    assert group["c0_min"] == {"$min": "$price"}
    assert group["c0_max"] == {"$max": "$price"}
    assert "c0_median" not in group
    assert "$median" not in repr(pipeline)
    assert pipeline[-1] == {"$replaceWith": "$rows"}


def test_describe_with_the_median(database):
    group = stages(products().describe("price", median=True))[0]["$group"]
    assert group["c0_median"] == {
        "$median": {"input": "$price", "method": "approximate"}
    }


def test_describe_without_the_median(database):
    group = stages(products().describe("price", median=False))[0]["$group"]
    assert "c0_median" not in group


def test_describe_needs_a_field(database):
    with pytest.raises(QueryError, match="at least one"):
        products().describe()


async def test_describe_gives_the_statistics_of_each_column(stock):
    rows = await products().describe("price", "name", median=False).to_list()
    by_column = {r["column"]: r for r in rows}
    assert [r["column"] for r in rows] == ["price", "name"]
    price = by_column["price"]
    assert price["count"] == 4
    assert price["null_count"] == 0
    assert price["mean"] == pytest.approx(3.0)
    assert price["min"] == pytest.approx(2.0)
    assert price["max"] == pytest.approx(4.0)
    assert by_column["name"]["mean"] is None
    assert by_column["name"]["min"] == "Choc"


async def test_describe_counts_missing_values(stock):
    rows = await products().describe("supplier_id", median=False).to_list()
    assert rows[0]["count"] == 0
    assert rows[0]["null_count"] == 4

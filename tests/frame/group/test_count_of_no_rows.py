"""`count` always gives one row, with zero when no row matches, and stays a plain
count inside a `facet` branch (docs/frame/group.md "Accumulators")."""

import json

import pytest

from beanie import Document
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


def test_count_builds_a_group_that_always_gives_one_row(database):
    assert stages(products().count("n")) == [
        {"$group": {"_id": None, "n": {"$sum": 1}}},
        {
            "$unionWith": {
                "pipeline": [{"$documents": [{"_id": None, "n": 0}]}]
            }
        },
        {"$group": {"_id": None, "n": {"$sum": "$n"}}},
        {"$project": {"_id": 0}},
    ]


def test_count_inside_a_facet_branch_stays_a_plain_count(database):
    # $unionWith and a nested $facet are both refused inside a $facet.
    frame = products().facet(total=lambda f: f.count("n"))
    assert stages(frame) == [{"$facet": {"total": [{"$count": "n"}]}}]


async def test_count_of_no_rows_is_one_row_with_zero(stock):
    rows = await products().filter(Product.price > 100).count().to_list()
    assert rows == [{"count": 0}]


async def test_count_gives_the_number_of_rows(stock):
    rows = await products().filter(Product.price > 2.5).count().to_list()
    assert rows == [{"count": 3}]


async def test_count_in_a_facet_runs_on_the_server(stock):
    rows = await (
        products()
        .filter(Product.price > 100)
        .facet(total=lambda f: f.count("n"))
        .to_list()
    )
    assert rows == [{"total": []}]
    rows = await products().facet(total=lambda f: f.count("n")).to_list()
    assert rows == [{"total": [{"n": 4}]}]

"""The small verbs work inside the branches of a `facet`
(docs/frame/reshape.md)."""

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


def products():
    return Product.find().frame()


async def test_the_verbs_work_inside_a_facet(stock):
    rows = await (
        products()
        .facet(
            kinds=lambda f: f.unique("category").count("n"),
            names=lambda f: f.rename(name="title").select("title"),
        )
        .to_list()
    )
    assert rows[0]["kinds"] == [{"n": 2}]
    assert {r["title"] for r in rows[0]["names"]} == {
        "Ham",
        "Tony",
        "Choc",
        "Dup",
    }

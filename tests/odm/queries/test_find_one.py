"""`find_one(criteria)` returns the first document that matches, or None; a
later `find_one` adds criteria to the same query (docs/odm/find.md, "Find one
document")."""

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Category(BaseModel):
    name: str


class Product(Document):
    name: str
    price: float
    stock: int = 0
    category: Category


async def add(name: str, price: float, stock: int = 0) -> Product:
    return await Product(
        name=name, price=price, stock=stock, category=Category(name="Candy")
    ).insert()


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


async def test_find_one_takes_a_dictionary_as_criterion(database):
    await add("Twix", 4.0)
    mars = await add("Mars", 8.0)
    await add("Gum", 12.0)

    assert (await Product.find_one({"name": "Mars"})).id == mars.id


async def test_find_one_without_a_match_is_none(database):
    await add("Twix", 4.0)

    assert await Product.find_one({"name": "wrong"}) is None


async def test_find_one_of_several_matches_gives_one_that_matches(database):
    for _ in range(10):
        await add("Mars", 8.0)
        await add("Gum", 12.0)

    found = await Product.find_one({"name": "Mars"})

    assert found.name == "Mars"


async def test_a_later_find_one_adds_criteria_to_the_same_query(database):
    await add("Twix", 4.0, stock=2)
    await add("Mars", 8.0, stock=1)
    await add("Gum", 12.0, stock=4)

    found = await Product.find_one(Product.price > 5).find_one(
        Product.stock < 3
    )
    nothing = await Product.find_one(Product.price > 100).find_one(
        Product.stock < 3
    )

    assert found.name == "Mars"
    assert nothing is None

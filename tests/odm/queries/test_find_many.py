"""`find` and `find_many` give a query over many documents; its result is read
with `to_list()` or `async for`; `find_all()` matches every document (docs/odm/
find.md, "Find many documents" and "All documents")."""

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class ProductProjection(BaseModel):
    name: str


class Product(Document):
    name: str
    price: float
    stock: int = 0
    label: str | None = None


class Plain(Document):
    number: int = 0


async def add_products() -> None:
    await Product.insert_many(
        [
            Product(name="Tony's", price=3.0, stock=10, label="dark"),
            Product(name="Twix", price=4.0, stock=2),
            Product(name="Mars", price=8.0, stock=1),
            Product(name="Gum", price=12.0, stock=4, label="mint"),
            Product(name="Kit Kat", price=5.0, stock=7),
        ]
    )


@pytest.fixture
async def database():
    async with init(Product, Plain) as database:
        yield database


async def test_find_many_takes_an_expression(database):
    await add_products()

    result = await Product.find_many(Product.name == "Mars").to_list()

    assert [row.name for row in result] == ["Mars"]


async def test_find_many_without_a_match_is_an_empty_list(database):
    await add_products()

    assert await Product.find_many({"name": "wrong"}).to_list() == []


async def test_a_later_find_many_adds_criteria_to_the_same_query(database):
    await add_products()

    query = Product.find_many(Product.price > 3).find_many(
        Product.label == None
    )
    result = await query.to_list()
    looped = [row async for row in query]

    assert sorted(row.name for row in result) == ["Kit Kat", "Mars", "Twix"]
    assert all(row.price > 3 and row.label is None for row in result)
    assert looped == result


async def test_find_all_gives_every_document_to_a_list_and_a_loop(database):
    await add_products()

    result = await Product.find_all().to_list()
    looped = [row async for row in Product.find_all()]

    assert len(result) == 5
    assert looped == result


async def open_cursors(database) -> int:
    status = await database.database.command("serverStatus")
    return status["metrics"]["cursor"]["open"]["total"]


async def test_to_list_with_a_length_leaves_no_cursor_open(database):
    await Plain.insert_many([Plain(number=n) for n in range(500)])
    before = await open_cursors(database)

    for _ in range(5):
        assert len(await Plain.find_all().to_list(3)) == 3

    assert await open_cursors(database) == before


async def test_find_many_can_be_awaited_directly(database):
    await add_products()

    awaited = await Product.find(Product.price > 3)
    listed = await Product.find(Product.price > 3).to_list()

    assert awaited == listed
    assert sorted(row.name for row in awaited) == [
        "Gum",
        "Kit Kat",
        "Mars",
        "Twix",
    ]
    assert [
        row.name for row in await Product.find_many(Product.name == "Mars")
    ] == ["Mars"]
    assert len(await Product.find_all()) == 5
    assert await Product.find(Product.name == "missing") == []


async def test_awaiting_and_iterating_the_same_find_many_query_both_work(
    database,
):
    await add_products()

    query = Product.find(Product.price > 3).sort("-price").skip(1).limit(2)
    awaited = await query
    looped = [row async for row in query]
    again = await query

    assert [row.name for row in awaited] == ["Mars", "Kit Kat"]
    assert looped == awaited
    assert again == awaited


async def test_awaiting_a_projected_find_many_returns_projection_models(
    database,
):
    await add_products()

    summaries = await (
        Product.find(Product.price > 5).sort("name").project(ProductProjection)
    )

    assert [type(row) for row in summaries] == [
        ProductProjection,
        ProductProjection,
    ]
    assert [row.name for row in summaries] == ["Gum", "Mars"]

"""`count()`, `exists()` and `first_or_none()` of a query and of a class
(docs/odm/find.md, "Counting and checking"): the number honors the skip and
the limit, `exists()` honors the skip, `first_or_none()` gives the first row in
the order of the query and leaves the query as it was."""

import asyncio

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Shelf(Document):
    label: str = ""


class Product(Document):
    name: str = ""
    price: int = 0
    group: str = ""
    shelf: Link[Shelf] | None = None


class Basket(Document):
    label: str = ""
    shelf: Link[Shelf] | None = None


@pytest.fixture
async def database():
    async with init(Shelf, Product, Basket) as database:
        yield database


@pytest.fixture
async def items(database):
    created = [
        Product(name=f"n{n}", price=n, group="a" if n % 2 else "b")
        for n in range(1, 6)
    ]
    for item in created:
        await item.insert()
    return created


async def add_products(count: int, name: str) -> None:
    await Product.insert_many(
        [Product(name=name, price=n) for n in range(count)]
    )


async def test_count(database):
    await add_products(3, "alpha")

    assert await Product.count() == 3


async def test_count_with_filter_query(database):
    await add_products(3, "alpha")
    await add_products(2, "beta")
    await add_products(1, "gamma")

    assert await Product.find_many({"name": "beta"}).count() == 2


async def test_count_with_limit(database):
    await add_products(4, "many")

    assert await Product.find_all().limit(1).count() == 1
    assert await Product.find_all().count() == 4


async def test_exists_with_a_filter_query(database):
    await add_products(4, "uno")
    await add_products(2, "dos")

    assert await Product.find_many({"name": "dos"}).exists() is True
    assert await Product.find_one({"name": "dos"}).exists() is True
    assert await Product.find_many({"name": "wrong"}).exists() is False


async def test_exists_honors_skip(items):
    assert not await Product.find().skip(5).exists()
    assert await Product.find().skip(4).exists()
    assert await Product.find().skip(4).limit(1).exists()
    assert await Product.find().sort("price").skip(4).exists()


async def test_exists_with_a_limit_and_without_skip(items):
    assert await Product.find().limit(1).exists()
    assert not await Product.find(Product.price > 100).limit(5).exists()


async def test_exists_honors_skip_with_links(database):
    await Basket().insert()

    assert await Basket.find(fetch_links=True).exists()
    assert not await Basket.find(fetch_links=True).skip(1).exists()


async def test_exists_agrees_with_count(items):
    for skip in range(7):
        query = Product.find().skip(skip)
        assert await query.exists() == (await query.count() > 0)


async def test_first_in_the_order_of_the_query(items):
    found = await Product.find().sort("-price").first_or_none()
    assert found is not None
    assert found.price == 5


async def test_nothing_gives_none(items):
    assert await Product.find(Product.price > 99).first_or_none() is None


async def test_skip_is_applied_first(items):
    found = await Product.find().sort("-price").skip(1).first_or_none()
    assert found is not None
    assert found.price == 4


async def test_skip_past_the_end_gives_none(items):
    assert await Product.find().skip(50).first_or_none() is None


async def test_projection_model(items):
    # a projection model is a plain pydantic model (BEANI-1908: a Document
    # subclass that init_beanie did not get refuses to work)
    class Cheap(BaseModel):
        name: str
        price: int

    found = await Product.find().project(Cheap).sort("price").first_or_none()
    assert isinstance(found, Cheap)


async def test_with_links(items):
    found = await Product.find(fetch_links=True).sort("price").first_or_none()
    assert found is not None
    assert found.price == 1


async def test_a_limit_of_the_query_is_ignored(items):
    found = await Product.find().sort("price").limit(3).first_or_none()
    assert found is not None
    assert found.price == 1


async def test_the_query_is_not_changed(items):
    query = Product.find(Product.price > 1).sort("price").limit(3)
    await query.first_or_none()
    assert len(await query.to_list()) == 3


async def test_together_with_to_list_on_one_object(items):
    query = Product.find().sort("price")
    first, many = await asyncio.gather(query.first_or_none(), query.to_list())
    assert first is not None
    assert first.price == 1
    assert len(many) == 5


async def test_the_copy_uses_the_session_of_the_query(items, database):
    async with database.client.start_session() as session:
        query = Product.find().sort("price").set_session(session)
        found = await query.first_or_none()
        assert found is not None
        assert query.session is session

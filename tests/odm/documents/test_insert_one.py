"""`insert()`, `create()` and `Model.insert_one(document)`: the row is written,
the id is filled, the answer is the same object, and what the call refuses."""

import pytest
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    price: float = 0
    tags: list[str] = []

    class Settings:
        is_root = True


class SpecialProduct(Product):
    pass


class Journal(Document):
    entries: int = 0


@pytest.fixture
async def database():
    async with init(Product, SpecialProduct, Journal) as database:
        yield database


async def test_insert_one_stores_and_returns_the_same_object(database):
    product = Product(name="a", price=1)

    result = await Product.insert_one(product)

    assert result is product
    assert product.id is not None
    stored = await Product.get_pymongo_collection().find_one(
        {"_id": product.id}
    )
    assert stored["name"] == "a"


async def test_insert_one_stores_the_fields_of_the_document(database):
    product = Product(name="a", price=2, tags=["x", "y"])

    result = await Product.insert_one(product)

    loaded = await Product.get(result.id)
    assert loaded is not None
    assert loaded.price == product.price
    assert loaded.tags == product.tags
    assert loaded.name == product.name


async def test_insert_one_accepts_an_instance_of_a_subclass(database):
    child = SpecialProduct(name="c")

    result = await Product.insert_one(child)

    assert result is child
    assert child.id is not None


async def test_insert_one_raises_the_error_of_insert_when_the_id_is_taken(
    database,
):
    product = Product(name="a")
    await Product.insert_one(product)
    again = Product(id=product.id, name="b")

    with pytest.raises(DuplicateKeyError):
        await Product.insert_one(again)


async def test_create_fills_the_id(database):
    product = Product(name="a")

    await product.create()

    assert isinstance(product.id, ObjectId)


async def test_insert_returns_the_document(database):
    product = Product(name="a")

    result = await product.insert()

    assert result is product


async def test_inserting_a_stored_document_again_breaks_the_id_index(database):
    product = Product(name="a")
    await product.insert()

    with pytest.raises(DuplicateKeyError):
        await product.insert()

    assert await Product.count() == 1


async def test_insert_one_refuses_what_is_not_an_instance(database):
    for bad in ({"name": "x"}, None, "text"):
        with pytest.raises(QueryError):
            await Product.insert_one(bad)

    assert await Product.count() == 0


async def test_insert_one_refuses_an_instance_of_another_class(database):
    with pytest.raises(QueryError) as caught:
        await Product.insert_one(Journal(entries=1))

    assert str(caught.value) == (
        "Product.insert_one takes an instance of Product, got Journal"
    )
    assert caught.value.beanie_hint == (
        "Pass an instance of the class, for example "
        "Model.insert_one(Model(name='x'))."
    )
    assert await Product.count() == 0


async def test_insert_one_refuses_an_instance_of_a_parent_class(database):
    with pytest.raises(QueryError):
        await SpecialProduct.insert_one(Product(name="r"))

    assert await Product.count() == 0

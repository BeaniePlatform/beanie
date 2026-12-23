"""`replace()` writes the whole document and never inserts: a document
without an id and a document whose row is gone are refused."""

import pytest
from bson import ObjectId

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str = ""
    price: float = 0.0
    tags: list[str] = []


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


async def test_replace_of_a_copy_writes_the_values_of_the_copy(database):
    product = await Product(name="a", price=1).insert()
    changed = product.model_copy(update={"name": "REPLACED_VALUE"})

    await changed.replace()

    stored = await Product.get(product.id)
    assert stored.name == "REPLACED_VALUE"


async def test_replace_returns_the_document(database):
    product = await Product(name="a").insert()

    result = await product.replace()

    assert result is product


async def test_replace_of_a_document_that_was_not_saved_is_refused(database):
    with pytest.raises(ValueError):
        await Product(name="a").replace()


async def test_replace_of_a_document_whose_row_is_gone_is_refused(database):
    product = Product(name="a")
    product.id = ObjectId()

    with pytest.raises(DocumentNotFoundError):
        await product.replace()

    assert await Product.count() == 0

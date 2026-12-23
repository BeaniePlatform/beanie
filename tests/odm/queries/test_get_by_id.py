"""`Document.get(id)` returns the stored document or None; a string id is
converted to the type of the id field (docs/odm/find.md, "Get one document by
id")."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Category(BaseModel):
    name: str


class Product(Document):
    name: str
    price: float
    stock: int = 0
    category: Category


class CustomCodeItem(Document):
    id: str | None = None
    label: str


@pytest.fixture
async def database():
    async with init(Product, CustomCodeItem) as database:
        yield database


@pytest.fixture
async def tony(database):
    await Product(
        name="Twix", price=4.0, stock=2, category=Category(name="Candy")
    ).insert()
    return await Product(
        name="Tony's", price=3.0, stock=10, category=Category(name="Chocolate")
    ).insert()


async def test_get_returns_the_stored_document(tony):
    assert await Product.get(tony.id) == tony


async def test_get_reads_a_string_id(tony):
    assert await Product.get(str(tony.id)) == tony


async def test_get_of_an_id_that_is_not_stored_is_none(tony):
    assert await Product.get(BeanieObjectId()) is None


@pytest.mark.parametrize(
    "wrong, type_name", [(5, "int"), (3.5, "float"), (b"x", "bytes")]
)
async def test_a_wrong_id_names_the_type_of_the_value_it_got(
    database, wrong, type_name
):
    # the id of Product is an ObjectId: none of these can be read as one
    with pytest.raises(QueryError) as caught:
        await Product.get(wrong)

    assert f"(the value is of type {type_name})" in str(caught.value)


async def test_get_none_is_refused_with_query_error_and_hint(database):
    with pytest.raises(QueryError) as caught:
        await Product.get(None)

    assert "get() needs an id, got None" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "bug of the caller" in hint
    assert "None" in hint


async def test_get_none_on_custom_optional_id_is_refused_too(database):
    with pytest.raises(QueryError) as caught:
        await CustomCodeItem.get(None)

    assert "get() needs an id, got None" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "bug of the caller" in hint
    assert "None" in hint

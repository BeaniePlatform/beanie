"""A projection model given where `skip()` or `limit()` wants a number is
refused at the call with a text and a hint that name the method that was
called and the keyword that takes a projection model, `projection_model`
(docs/odm/find.md, "All documents")."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Product(Document):
    name: str = ""


class ProductView(BaseModel):
    name: str = ""


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


CALLS = {
    "skip": {
        "FindMany.skip": lambda: Product.find().skip(ProductView),
        "find(skip=)": lambda: Product.find(skip=ProductView),
        "find_all(skip=)": lambda: Product.find_all(skip=ProductView),
        "all(skip=)": lambda: Product.all(skip=ProductView),
        "AggregationQuery.skip": lambda: Product.aggregate([]).skip(
            ProductView
        ),
    },
    "limit": {
        "FindMany.limit": lambda: Product.find().limit(ProductView),
        "find(limit=)": lambda: Product.find(limit=ProductView),
        "find_all(limit=)": lambda: Product.find_all(limit=ProductView),
        "AggregationQuery.limit": lambda: Product.aggregate([]).limit(
            ProductView
        ),
    },
}


@pytest.mark.parametrize(
    "method, call",
    [(method, call) for method, calls in CALLS.items() for call in calls],
)
def test_the_text_and_the_hint_name_the_method_and_the_keyword(
    database, method, call
):
    with pytest.raises(QueryError) as caught:
        CALLS[method][call]()

    assert str(caught.value).startswith(
        f"{method}() takes a whole number, got the class ProductView."
    )
    assert "keyword projection_model" in str(caught.value)
    assert caught.value.beanie_hint == (
        "Give a projection model as the keyword projection_model, for "
        "example find_all(projection_model=ProductView), or call "
        f"project(ProductView); {method}() takes a number."
    )

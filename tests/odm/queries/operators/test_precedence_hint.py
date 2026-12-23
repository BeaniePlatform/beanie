"""A comparison that lacks its parentheses (`a > 1 & b < 5`, `(a > 1) & 5`) is
refused with ONE hint: it shows the operator the caller wrote (`&` or `|`),
whichever side of the operator holds the mistake (docs/odm/find.md,
"Criteria")."""

import operator

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Product(Document):
    price: int = 0
    stock: int = 0


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def hint_for(symbol):
    return (
        f"Put each comparison in parentheses: "
        f"(Product.price > 1) {symbol} (Product.stock < 5)."
    )


# every way the mistake can be made, as a call of the operator
MISTAKES = {
    "a number on the left of a field": lambda join: join(1, Product.stock),
    "a field on the left": lambda join: join(Product.stock, 1),
    "a comparison and a number": lambda join: join(Product.price > 1, 5),
    "a number and a comparison": lambda join: join(5, Product.price > 1),
    "a comparison and a field": lambda join: join(
        Product.price > 1, Product.stock
    ),
}


@pytest.mark.parametrize("name", MISTAKES)
@pytest.mark.parametrize(
    "join, symbol", [(operator.and_, "&"), (operator.or_, "|")]
)
def test_the_hint_shows_the_operator_that_was_written(
    database, name, join, symbol
):
    with pytest.raises(QueryError) as caught:
        MISTAKES[name](join)

    assert caught.value.beanie_hint == hint_for(symbol)
    assert str(caught.value).startswith(f"{symbol} joins two comparisons")

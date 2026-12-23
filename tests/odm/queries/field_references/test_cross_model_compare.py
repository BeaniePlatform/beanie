"""Comparing a field with a field of ANOTHER model is refused: it would build
a `$expr` that reads a field the first model does not have. Two fields of one
model, and a field and a plain value, compare."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Cart(Document):
    price: int = 0
    quantity: int = 0


class Dog(Document):
    bark: int = 0


class Vehicle(Document):
    wheels: int = 0

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int = 0


@pytest.fixture
async def database():
    async with init(Cart, Dog, Vehicle, Car) as database:
        yield database


@pytest.mark.parametrize(
    "make",
    [
        lambda: Cart.price == Dog.bark,
        lambda: Cart.price != Dog.bark,
        lambda: Cart.price > Dog.bark,
        lambda: Cart.price <= Dog.bark,
    ],
)
def test_fields_of_two_models_are_refused(database, make):
    with pytest.raises(QueryError) as caught:
        make()

    assert "another model" in str(caught.value)
    assert "Dog.bark" in str(caught.value)
    assert caught.value.beanie_hint


def test_fields_of_one_model_compare(database):
    assert (Cart.price == Cart.quantity).query == {
        "$expr": {"$eq": ["$price", "$quantity"]}
    }


def test_a_child_field_and_a_root_field_of_one_family_compare(database):
    query = (Car.doors > Vehicle.wheels).query

    assert query == {"$expr": {"$gt": ["$doors", "$wheels"]}}


def test_a_field_and_a_plain_value_compare(database):
    assert (Cart.price == 3).query == {"price": 3}

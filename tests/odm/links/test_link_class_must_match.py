"""A `Link` that is already made stands in a field `Link[T]` only when its class
is `T` or a subclass of it: a `Link` of another class, or of a parent class, is
refused with a hint when the document is made. A subclass stays allowed and is
kept as the same object."""

import pytest
from bson import DBRef, ObjectId
from pydantic import ValidationError

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Animal(Document):
    class Settings:
        is_root = True


class Dog(Animal):
    pass


class Cat(Animal):
    pass


class Kennel(Document):
    dog: Link[Dog]
    animal: Link[Animal]


@pytest.fixture
async def database():
    async with init(Animal, Dog, Kennel) as database:
        yield database


@pytest.fixture
async def database_with_cat():
    async with init(Animal, Dog, Cat, Kennel) as database:
        yield database


def link_to(cls):
    return Link(DBRef("Animal", ObjectId()), cls)


@pytest.mark.parametrize("other", [Animal, Cat], ids=lambda c: c.__name__)
def test_a_link_of_another_class_is_refused_with_a_hint(
    database_with_cat, other
):
    with pytest.raises(ValidationError, match=other.__name__) as caught:
        Kennel(dog=link_to(other), animal=link_to(Animal))
    assert "Link[Dog]" in str(caught.value) or "Dog" in str(caught.value)


def test_the_refusal_says_what_to_give(database_with_cat):
    with pytest.raises(ValidationError) as caught:
        Kennel(dog=link_to(Cat), animal=link_to(Animal))
    error = caught.value.errors()[0]
    assert error["msg"] == (
        "Value error, A Link to Cat cannot stand in for a Link[Dog]."
    )
    assert error["ctx"]["error"].beanie_hint == (
        "Give a Link to Dog (or to a subclass of it), or declare the field "
        "as Link[Cat]."
    )


def test_a_link_of_a_subclass_is_accepted(database):
    dog_link = link_to(Dog)
    kennel = Kennel(dog=link_to(Dog), animal=dog_link)
    assert kennel.animal is dog_link
    assert kennel.animal.document_class is Dog


def test_a_link_of_the_target_class_is_accepted_as_it_is(database):
    link = link_to(Dog)
    assert Kennel(dog=link, animal=link_to(Animal)).dog is link

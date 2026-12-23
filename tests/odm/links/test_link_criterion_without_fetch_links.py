"""A criterion on a field of a linked document, without `fetch_links`, is
refused. The message says what happened and the hint says the fix, written
with the class and the field of the user."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Door(Document):
    height: int


class Window(Document):
    width: int


class House(Document):
    name: str
    door: Link[Door]


class Villa(Document):
    name: str
    entrance: Link[Door]


class Cabin(Document):
    name: str
    windows: list[Link[Window]] = []


@pytest.fixture
async def database():
    async with init(Door, Window, House, Villa, Cabin) as database:
        yield database


READS = {
    "to_list": lambda criterion: House.find(criterion).to_list(),
    "count": lambda criterion: House.find(criterion).count(),
    "exists": lambda criterion: House.find(criterion).exists(),
    "find_one": lambda criterion: House.find_one(criterion),
}


@pytest.mark.parametrize("read", sorted(READS))
async def test_the_message_says_what_happened_and_the_hint_the_fix(
    database, read
):
    with pytest.raises(QueryError) as caught:
        await READS[read](House.door.height > 205)
    assert str(caught.value) == (
        "a criterion on a field of a linked document finds nothing when the "
        "links are not fetched."
    )
    assert caught.value.beanie_hint == (
        "Add fetch_links=True to the query, for example "
        "House.find(House.door.<field> == <value>, fetch_links=True)."
    )


async def test_the_example_of_the_hint_names_the_class_of_the_user(database):
    with pytest.raises(QueryError) as caught:
        await House.find(House.door.height > 205).to_list()
    assert "Order" not in caught.value.beanie_hint
    assert "customer" not in caught.value.beanie_hint
    assert str(caught.value) != caught.value.beanie_hint


async def test_the_hint_names_the_link_that_the_criterion_crosses(database):
    with pytest.raises(QueryError) as caught:
        await Villa.find(Villa.entrance.height > 205).to_list()
    assert caught.value.beanie_hint == (
        "Add fetch_links=True to the query, for example "
        "Villa.find(Villa.entrance.<field> == <value>, fetch_links=True)."
    )


async def test_the_hint_names_a_list_link_that_the_criterion_crosses(database):
    with pytest.raises(QueryError) as caught:
        await Cabin.find(Cabin.windows.width > 50).to_list()
    assert "Cabin.windows.<field>" in caught.value.beanie_hint
    assert "door" not in caught.value.beanie_hint

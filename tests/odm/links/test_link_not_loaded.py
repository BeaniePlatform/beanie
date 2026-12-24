"""Using a link that was not fetched as if it were the document raises
`LinkNotLoadedError` (docs/odm/relations.md, "Reading links")."""

import copy
import pickle

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import BeanieError, LinkNotLoadedError
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Door(Document):
    height: int = 0


class House(Document):
    door: Link[Door]
    windows: list[Link[Door]] = []


class Person(Document):
    name: str = ""
    homes: list[BackLink["Home"]] = Field(
        json_schema_extra={"original_field": "owner"}
    )


class Home(Document):
    owner: Link[Person]


@pytest.fixture
async def database():
    async with init(Door, House, Person, Home) as database:
        door = Door(height=2)
        await House(door=door, windows=[door]).insert(
            link_rule=WriteRules.WRITE
        )
        person = await Person(name="a").insert()
        await Home(owner=person).insert()
        yield database


async def unfetched() -> House:
    house = await House.find_one()
    assert house is not None
    return house


def assert_not_loaded(error: LinkNotLoadedError, *words: str) -> None:
    assert isinstance(error, BeanieError)
    assert isinstance(error, AttributeError)
    for word in words:
        assert word in str(error)
    assert error.beanie_hint is not None
    assert "fetch_link" in error.beanie_hint
    assert "fetch_links=True" in error.beanie_hint


async def test_a_field_and_a_method_of_the_target_say_the_link(database):
    house = await unfetched()
    with pytest.raises(LinkNotLoadedError) as field:
        house.door.height
    assert_not_loaded(field.value, "height", "Door")
    with pytest.raises(LinkNotLoadedError) as method:
        house.door.save
    assert_not_loaded(method.value, "save", "Door")
    with pytest.raises(LinkNotLoadedError) as item:
        house.windows[0].height
    assert_not_loaded(item.value, "height")


async def test_a_back_link_that_is_not_fetched_says_so(database):
    person = await Person.find_one()
    assert person is not None
    with pytest.raises(LinkNotLoadedError) as caught:
        person.homes[0].owner
    assert_not_loaded(caught.value, "owner", "Home")


async def test_hasattr_and_getattr_with_a_default_still_answer(database):
    house = await unfetched()
    assert not hasattr(house.door, "height")
    assert getattr(house.door, "height", None) is None
    assert hasattr(house.door, "fetch")


async def test_copy_pickle_repr_and_dump_of_a_link_still_work(database):
    house = await unfetched()
    link = house.door
    assert copy.copy(link) == link
    assert copy.deepcopy(link) == link
    assert pickle.loads(pickle.dumps(link)) == link
    assert repr(link).startswith("Link(Door")
    assert house.model_dump()["door"].collection == "Door"
    assert house.model_copy(deep=True).door == link
    person = await Person.find_one()
    assert person is not None
    back = person.homes[0]
    assert copy.deepcopy(back) == back
    assert pickle.loads(pickle.dumps(back)) == back
    with pytest.raises(LinkNotLoadedError) as caught:
        link.height
    error = caught.value
    assert str(pickle.loads(pickle.dumps(error))) == str(error)


async def test_a_fetched_link_is_the_document(database):
    house = await unfetched()
    await house.fetch_link(House.door)
    assert house.door.height == 2

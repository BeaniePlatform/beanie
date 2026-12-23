"""The dump of a document with links: a link that was fetched is written whole,
a link that was not fetched is written in the shape the database stores (a
`DBRef` in the python mode, `{"$ref", "$id"}` in the JSON mode), a document
that is being written above is written as that reference (a cycle is cut, no
error), and there is no option: the `beanie_links` context key and the Beanie
`model_dump` are gone."""

import json

import pytest
from bson import DBRef
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.contract


class Owner(Document):
    name: str = ""
    cars: list[BackLink["Car"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )


class Car(Document):
    model: str = ""
    owner: Link[Owner]
    spare: Link[Owner] | None = None
    friends: list[Link[Owner]] = Field(default_factory=list)


@pytest.fixture
async def database():
    async with init(Owner, Car) as database:
        yield database


def reference(model, document_id):
    return DBRef(model.get_pymongo_collection().name, document_id)


def database_shape(model, document):
    return {
        "$ref": model.get_pymongo_collection().name,
        "$id": str(document.id),
    }


async def world():
    owner = await Owner(name="ann").insert()
    other = await Owner(name="bob").insert()
    car = await Car(model="m", owner=owner, friends=[other]).insert()
    return owner, other, car


async def test_an_unfetched_link_is_the_database_shape_in_json(database):
    owner, other, car = await world()
    loaded = await Car.get(car.id)
    data = json.loads(loaded.model_dump_json())
    assert data["owner"] == database_shape(Owner, owner)
    assert data["friends"] == [database_shape(Owner, other)]
    assert data["spare"] is None
    assert loaded.model_dump(mode="json")["owner"] == database_shape(
        Owner, owner
    )


async def test_an_unfetched_link_is_a_dbref_in_python_mode(database):
    owner, other, car = await world()
    loaded = await Car.get(car.id)
    data = loaded.model_dump()
    assert isinstance(data["owner"], DBRef)
    assert data["owner"] == reference(Owner, owner.id)
    assert data["friends"] == [reference(Owner, other.id)]
    assert data["spare"] is None


async def test_a_fetched_link_is_written_whole_in_both_modes(database):
    _, _, car = await world()
    loaded = await Car.get(car.id, fetch_links=True)
    data = loaded.model_dump()
    assert data["owner"]["name"] == "ann"
    assert data["friends"][0]["name"] == "bob"
    in_json = loaded.model_dump(mode="json")
    assert in_json["owner"]["name"] == "ann"
    assert in_json["friends"][0]["name"] == "bob"


async def test_a_cycle_is_cut_to_the_database_shape_in_json(database):
    _, _, car = await world()
    loaded = await Car.get(car.id, fetch_links=True, nesting_depth=3)
    data = json.loads(loaded.model_dump_json())
    # car -> owner (whole) -> its cars (whole, but the root car is the shape)
    assert data["owner"]["name"] == "ann"
    assert data["owner"]["cars"] == [database_shape(Car, car)]


async def test_a_cycle_is_cut_to_a_dbref_in_python_mode(database):
    _, _, car = await world()
    loaded = await Car.get(car.id, fetch_links=True, nesting_depth=3)
    data = loaded.model_dump()
    assert data["owner"]["cars"] == [reference(Car, car.id)]


async def test_the_context_key_of_the_old_mode_does_nothing(database):
    _, _, car = await world()
    loaded = await Car.get(car.id, fetch_links=True)
    plain = loaded.model_dump(mode="json")
    for value in ("refs", "documents", "anything"):
        assert (
            loaded.model_dump(mode="json", context={"beanie_links": value})
            == plain
        )
        assert (
            json.loads(loaded.model_dump_json(context={"beanie_links": value}))
            == plain
        )


def test_model_dump_is_the_one_of_pydantic(database):
    assert "model_dump" not in Document.__dict__
    assert "model_dump_json" not in Document.__dict__
    assert Car.model_dump is BaseModel.model_dump


async def test_a_cut_cycle_loads_back_in_python_mode(database):
    owner, _, car = await world()
    fetched = await Car.get(car.id, fetch_links=True, nesting_depth=2)
    data = fetched.model_dump()
    assert isinstance(data["owner"]["cars"][0], DBRef)
    again = Car.model_validate(data)
    assert again.owner.id == owner.id
    assert [type(item) for item in again.owner.cars] == [BackLink]


async def test_a_cut_cycle_loads_back_in_json_mode(database):
    owner, _, car = await world()
    fetched = await Car.get(car.id, fetch_links=True, nesting_depth=2)
    again = Car.model_validate_json(fetched.model_dump_json())
    assert again.owner.id == owner.id
    assert [type(item) for item in again.owner.cars] == [BackLink]

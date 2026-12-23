"""`with_children=True` together with `fetch_links=True` fetches `Link` and
`BackLink` fields declared only on child (and grandchild) document classes,
without polluting sibling or parent instances that do not declare them."""

import pytest
from pydantic import ConfigDict, Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str


class Garage(Document):
    city: str
    manager: Link[Owner]


class Inspection(Document):
    passed: bool
    vehicle: Link["Vehicle"]


class Vehicle(Document):
    label: str

    class Settings:
        is_root = True


class Car(Vehicle):
    owner: Link[Owner]
    garages: list[Link[Garage]] = Field(default_factory=list)
    inspections: list[BackLink[Inspection]] = Field(
        default_factory=list, json_schema_extra={"original_field": "vehicle"}
    )


class ElectricCar(Car):
    charger_owner: Link[Owner]


class Bike(Vehicle):
    model_config = ConfigDict(extra="allow")
    gears: int


@pytest.fixture
async def database():
    async with init(
        Owner, Garage, Inspection, Vehicle, Car, ElectricCar, Bike
    ) as database:
        yield database


async def test_find_with_children_fetches_child_only_links_and_back_links(
    database,
):
    owner = await Owner(name="Alice").insert()
    manager = await Owner(name="Bob").insert()
    garage = await Garage(city="Austin", manager=manager).insert()
    car = await Car(label="sedan", owner=owner, garages=[garage]).insert()
    await Inspection(passed=True, vehicle=car).insert()
    await Bike(label="road", gears=21).insert()
    await Vehicle(label="plain").insert()

    docs = await Vehicle.find(with_children=True, fetch_links=True).to_list()
    by_label = {doc.label: doc for doc in docs}

    fetched_car = by_label["sedan"]
    assert isinstance(fetched_car, Car)
    assert isinstance(fetched_car.owner, Owner)
    assert fetched_car.owner.name == "Alice"
    assert len(fetched_car.garages) == 1
    assert isinstance(fetched_car.garages[0], Garage)
    assert fetched_car.garages[0].city == "Austin"
    assert isinstance(fetched_car.garages[0].manager, Owner)
    assert fetched_car.garages[0].manager.name == "Bob"
    assert len(fetched_car.inspections) == 1
    assert isinstance(fetched_car.inspections[0], Inspection)
    assert fetched_car.inspections[0].passed is True

    fetched_bike = by_label["road"]
    assert isinstance(fetched_bike, Bike)
    assert fetched_bike.gears == 21
    extra_keys = set(fetched_bike.model_extra or {})
    assert not (
        extra_keys & {"owner", "garages", "inspections", "charger_owner"}
    )

    fetched_plain = by_label["plain"]
    assert type(fetched_plain) is Vehicle


async def test_find_one_and_get_with_children_fetch_child_only_links(database):
    owner = await Owner(name="Alice").insert()
    car = await Car(label="coupe", owner=owner).insert()

    found = await Vehicle.find_one(
        Vehicle.id == car.id, with_children=True, fetch_links=True
    )
    assert isinstance(found, Car)
    assert isinstance(found.owner, Owner)
    assert found.owner.name == "Alice"

    got = await Vehicle.get(car.id, with_children=True, fetch_links=True)
    assert isinstance(got, Car)
    assert isinstance(got.owner, Owner)
    assert got.owner.name == "Alice"


async def test_find_with_children_fetches_grandchild_only_link(database):
    owner = await Owner(name="Alice").insert()
    charger_owner = await Owner(name="ChargeCo").insert()
    ev = await ElectricCar(
        label="ev-1", owner=owner, charger_owner=charger_owner
    ).insert()

    fetched = await Vehicle.find_one(
        Vehicle.id == ev.id, with_children=True, fetch_links=True
    )
    assert isinstance(fetched, ElectricCar)
    assert isinstance(fetched.owner, Owner)
    assert fetched.owner.name == "Alice"
    assert isinstance(fetched.charger_owner, Owner)
    assert fetched.charger_owner.name == "ChargeCo"

    fetched_from_car = await Car.find_one(
        Car.id == ev.id, with_children=True, fetch_links=True
    )
    assert isinstance(fetched_from_car, ElectricCar)
    assert isinstance(fetched_from_car.owner, Owner)
    assert fetched_from_car.owner.name == "Alice"
    assert isinstance(fetched_from_car.charger_owner, Owner)
    assert fetched_from_car.charger_owner.name == "ChargeCo"


async def test_find_with_children_filters_on_child_only_link_field(database):
    alice = await Owner(name="Alice").insert()
    bob = await Owner(name="Bob").insert()
    await Car(label="alice-car", owner=alice).insert()
    await Car(label="bob-car", owner=bob).insert()
    await Bike(label="bike", gears=12).insert()

    docs = await Vehicle.find(
        {"owner.name": "Alice"}, with_children=True, fetch_links=True
    ).to_list()

    assert len(docs) == 1
    assert isinstance(docs[0], Car)
    assert docs[0].label == "alice-car"
    assert isinstance(docs[0].owner, Owner)
    assert docs[0].owner.name == "Alice"


async def test_find_with_children_respects_nesting_depths_per_field_for_child_link(
    database,
):
    owner = await Owner(name="Alice").insert()
    manager = await Owner(name="Bob").insert()
    garage = await Garage(city="Austin", manager=manager).insert()
    car = await Car(label="sedan", owner=owner, garages=[garage]).insert()

    fetched = await Vehicle.find_one(
        Vehicle.id == car.id,
        with_children=True,
        fetch_links=True,
        nesting_depths_per_field={"owner": 1, "garages": 1},
    )

    assert isinstance(fetched, Car)
    assert isinstance(fetched.owner, Owner)
    assert fetched.owner.name == "Alice"
    assert len(fetched.garages) == 1
    assert isinstance(fetched.garages[0], Garage)
    assert isinstance(fetched.garages[0].manager, Link)


async def test_find_with_children_sorts_and_limits_on_child_only_link_field(
    database,
):
    zoe = await Owner(name="Zoe").insert()
    alice = await Owner(name="Alice").insert()
    mike = await Owner(name="Mike").insert()
    await Car(label="zoe-car", owner=zoe).insert()
    await Car(label="alice-car", owner=alice).insert()
    await Car(label="mike-car", owner=mike).insert()
    await Bike(label="bike", gears=12).insert()

    docs = (
        await Vehicle.find(
            Vehicle.label != "bike", with_children=True, fetch_links=True
        )
        .sort("owner.name")
        .limit(1)
        .to_list()
    )

    assert len(docs) == 1
    assert isinstance(docs[0], Car)
    assert docs[0].label == "alice-car"
    assert isinstance(docs[0].owner, Owner)
    assert docs[0].owner.name == "Alice"


async def test_find_without_children_with_fetch_links_excludes_child_documents(
    database,
):
    owner = await Owner(name="Alice").insert()
    await Car(label="sedan", owner=owner).insert()
    await Vehicle(label="plain").insert()

    docs = await Vehicle.find(with_children=False, fetch_links=True).to_list()

    assert len(docs) == 1
    assert type(docs[0]) is Vehicle
    assert docs[0].label == "plain"


async def test_find_without_children_rejects_child_only_nesting_depth_field(
    database,
):
    with pytest.raises(QueryError) as exc_info:
        await Vehicle.find(
            with_children=False,
            fetch_links=True,
            nesting_depths_per_field={"owner": 1},
        ).to_list()

    assert "owner" in str(exc_info.value)
    assert "no link field of Vehicle" in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None
    assert "link fields" in exc_info.value.beanie_hint

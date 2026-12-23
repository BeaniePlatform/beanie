"""docs/odm/inheritance.md: the examples of the page and the rules it states
(BEANI-2360 F33, F34, F35). The page shows a pet shop sketch with a vehicle
family; the classes here use the same names, each in a collection of its own."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.actions import Insert, after_event
from beanie.exceptions import NotSupportedError
from beanie.fields import Link
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "inheritance.md"


class Plain(Document):
    a: int


class PlainChild(Plain):
    b: int


class Vehicle(Document):
    color: str

    class Settings:
        name = "docs_inheritance_vehicle"
        is_root = True


class Bicycle(Vehicle):
    frame: int


class Car(Vehicle):
    body: str


class Bus(Car):
    seats: int


class Owner(Document):
    name: str
    vehicles: list[Link[Vehicle]] = []

    class Settings:
        name = "docs_inheritance_owner"


class Animal(Document):
    name: str

    class Settings:
        name = "docs_inheritance_animal"
        is_root = True


class Dog(Animal):
    class Settings:
        class_value = "dog"


class Puppy(Dog):
    pass


class Stray(Dog):
    class Settings:
        is_root = True


class Cat(Animal):
    class Settings:
        class_value = ""


class Tool(Document):
    name: str

    class Settings:
        name = "docs_inheritance_tool"
        class_value = "ignored"


class Noisy(Document):
    color: str

    @after_event(Insert)
    def note(self):
        NOTED.append(type(self).__name__)

    class Settings:
        name = "docs_inheritance_noisy"
        is_root = True


class NoisyCar(Noisy):
    body: str


class Fuelled(BaseModel):
    fuel: str | None = None


class Truck(Vehicle, Fuelled):
    load: int


class OtherRoot(Document):
    class Settings:
        name = "docs_inheritance_other_root"


NOTED: list[str] = []


@pytest.fixture
async def world(fresh):
    NOTED.clear()
    db = await fresh(
        Plain,
        PlainChild,
        Vehicle,
        Bicycle,
        Car,
        Bus,
        Truck,
        Owner,
        Animal,
        Dog,
        Puppy,
        Stray,
        Cat,
        Tool,
        Noisy,
        NoisyCar,
    )
    return db


async def test_a_plain_child_has_its_own_collection(world):
    assert Plain.beanie_model.collection_name == "Plain"
    assert PlainChild.beanie_model.collection_name == "PlainChild"
    await PlainChild(a=1, b=2).insert()
    assert await Plain.count() == 0


async def test_the_family_shares_the_collection_and_stores_the_class_id(world):
    await Vehicle(color="red").insert()
    await Bicycle(color="blue", frame=54).insert()
    await Car(color="green", body="sedan").insert()
    await Bus(color="yellow", body="long", seats=40).insert()

    rows = world["docs_inheritance_vehicle"]
    stored = sorted([row["_class_id"] async for row in rows.find()])
    assert stored == [
        "Vehicle",
        "Vehicle.Bicycle",
        "Vehicle.Car",
        "Vehicle.Car.Bus",
    ]
    for member in (Bicycle, Car, Bus):
        assert (
            member.beanie_model.collection_name == "docs_inheritance_vehicle"
        )


async def test_a_query_returns_the_class_and_with_children_its_children(world):
    await Vehicle(color="red").insert()
    await Bicycle(color="blue", frame=54).insert()
    await Car(color="green", body="sedan").insert()
    bus = await Bus(color="yellow", body="long", seats=40).insert()

    assert [type(v) for v in await Vehicle.find().to_list()] == [Vehicle]
    everything = await Vehicle.find(with_children=True).to_list()
    assert sorted(type(v).__name__ for v in everything) == [
        "Bicycle",
        "Bus",
        "Car",
        "Vehicle",
    ]
    assert sorted(
        type(v).__name__ for v in await Car.find(with_children=True).to_list()
    ) == ["Bus", "Car"]
    assert [type(v) for v in await Car.find().to_list()] == [Car]

    assert len(await Vehicle.find_all(with_children=True).to_list()) == 4
    assert await Car.count() == 1
    assert await Car.find(with_children=True).count() == 2
    assert sorted(await Car.distinct("color", with_children=True)) == [
        "green",
        "yellow",
    ]
    assert (await Bus.find_one(Bus.seats == 40)).id == bus.id
    assert await Vehicle.get(bus.id) is None
    assert type(await Vehicle.get(bus.id, with_children=True)) is Bus


async def test_delete_all_of_a_class_deletes_only_the_rows_of_that_class(
    world,
):
    await Vehicle(color="red").insert()
    await Car(color="green", body="sedan").insert()
    await Bus(color="yellow", body="long", seats=40).insert()

    await Vehicle.delete_all()

    left = await Vehicle.find_all(with_children=True).to_list()
    assert sorted(type(v).__name__ for v in left) == ["Bus", "Car"]

    await Vehicle.delete_all(with_children=True)

    assert await Vehicle.find_all(with_children=True).count() == 0


async def test_a_link_to_the_top_class_loads_the_right_class(world):
    car = await Car(color="green", body="sedan").insert()
    owner = await Owner(name="Ann", vehicles=[car]).insert()

    loaded = await Owner.get(owner.id, fetch_links=True)

    assert type(loaded.vehicles[0]) is Car


async def test_an_action_of_the_top_class_runs_for_a_child_with_its_class(
    world,
):
    await NoisyCar(color="green", body="sedan").insert()

    assert NOTED == ["NoisyCar"]


async def test_your_own_class_id_is_stored_and_used_by_queries(world):
    await Dog(name="rex").insert()
    await Cat(name="tom").insert()

    rows = world["docs_inheritance_animal"]
    stored = sorted([row["_class_id"] async for row in rows.find()])
    assert stored == ["", "dog"]
    found = await Animal.find(with_children=True).to_list()
    assert sorted(type(a).__name__ for a in found) == ["Cat", "Dog"]
    named = await Animal.find(
        Dog.beanie_family.class_key == "dog", with_children=True
    ).to_list()
    assert [a.name for a in named] == ["rex"]
    assert (await Dog.find_one(Dog.name == "rex")).name == "rex"


async def test_a_child_of_a_custom_value_gets_the_value_and_its_own_name(
    world,
):
    assert Dog.beanie_family.class_id == "dog"
    assert Puppy.beanie_family.class_id == "dog.Puppy"
    await Puppy(name="bit").insert()
    rows = world["docs_inheritance_animal"]
    assert [row["_class_id"] async for row in rows.find()] == ["dog.Puppy"]


async def test_an_empty_class_value_is_valid(world):
    assert Cat.beanie_family.class_id == ""
    await Cat(name="tom").insert()
    assert [type(a) for a in await Cat.find().to_list()] == [Cat]


async def test_a_class_value_outside_a_family_is_ignored(world):
    await Tool(name="saw").insert()

    row = await world["docs_inheritance_tool"].find_one()
    assert "_class_id" not in row


async def test_a_mixin_adds_fields_and_a_second_document_parent_is_refused(
    fresh,
):
    await fresh(Vehicle, Truck)
    truck = await Truck(color="red", load=3).insert()
    assert truck.fuel is None

    class Both(Vehicle, OtherRoot):
        pass

    with pytest.raises(NotSupportedError) as caught:
        await fresh(Vehicle, OtherRoot, Both)
    assert "Both" in str(caught.value)
    assert caught.value.beanie_hint


async def test_a_parent_that_is_not_in_the_list_is_set_up_too(fresh):
    await fresh(Bicycle, Car)

    assert Car.beanie_family.root is Vehicle
    assert Vehicle.beanie_model.collection_name == "docs_inheritance_vehicle"
    await Car(color="red", body="sedan").insert()
    await Bicycle(color="blue", frame=54).insert()
    found = await Vehicle.find(with_children=True).to_list()
    assert sorted(type(v).__name__ for v in found) == ["Bicycle", "Car"]


async def test_is_root_below_a_member_of_a_family_starts_no_new_family(world):
    assert Stray.beanie_family.root is Animal
    assert Stray.beanie_family.parent is Dog
    assert Stray.beanie_family.class_id == "dog.Stray"
    assert Stray.beanie_model.collection_name == "docs_inheritance_animal"
    await Stray(name="pip").insert()
    found = await Animal.find(with_children=True).to_list()
    assert [type(a) for a in found] == [Stray]


def test_the_page_names_the_silent_rules_of_the_class_value():
    page = PAGE.read_text(encoding="utf8")
    bullets = [line for line in page.splitlines() if line.startswith("- ")]
    for rule in (
        "A child that has no `class_value` of its own gets the class value "
        "of its parent, a dot and its class name.",
        '`class_value = ""` is a valid value.',
        "`class_value` of a class that is not in a family is ignored.",
        "`is_root = True` on a class below a member of a family starts no "
        "new family.",
        "A parent that is not in the list given to `init_beanie()` is set "
        "up as well",
    ):
        assert [b for b in bullets if rule in b] != [], rule
    assert "dog.Puppy" in page
    assert "delete_all(with_children=True)" in page

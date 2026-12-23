"""A Frame of a class in a family reads the documents of that class and of its
children, not of the whole family (docs/frame/index.md "A family of classes"):
a root reads all of them, a child its own subtree, a leaf its own rows, and a
member of an empty root its own rows only, as `Model.find()` does. The class
key is a column of the result."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Animal(Document):
    name: str

    class Settings:
        is_root = True


class Dog(Animal):
    tricks: int = 0


class Puppy(Dog):
    pass


class Cat(Animal):
    lives: int = 9


class Vehicle(Document):
    color: str

    class Settings:
        is_root = True


class Bicycle(Vehicle):
    frame: int
    wheels: int


class Car(Vehicle):
    body: str


class Machine(Document):
    color: str

    class Settings:
        is_root = True
        class_key = "type"


class Scooter(Machine):
    class Settings:
        class_value = "two-wheeler"

    wheels: int


class Pet(Document):
    """The empty root of two members that share one collection."""

    class Settings:
        is_root = True


class Tomcat(Pet):
    name: str

    class Settings:
        class_value = "tomcat"


class Hound(Pet):
    name: str

    class Settings:
        class_value = "hound"


@pytest.fixture
async def database():
    async with init(
        Animal,
        Dog,
        Puppy,
        Cat,
        Vehicle,
        Bicycle,
        Car,
        Machine,
        Scooter,
        Pet,
        Tomcat,
        Hound,
    ) as database:
        yield database


@pytest.fixture
async def animals(database):
    await Animal(name="animal").insert()
    await Dog(name="dog").insert()
    await Puppy(name="puppy").insert()
    await Cat(name="cat").insert()


@pytest.fixture
async def vehicles(database):
    await Car(color="red", body="sedan").insert()
    await Bicycle(color="blue", frame=1, wheels=2).insert()


@pytest.fixture
async def pets(database):
    for name in ("tom", "kit"):
        await Tomcat(name=name).insert()
    for name in ("rex", "fido", "max"):
        await Hound(name=name).insert()


async def names(frame):
    return sorted(row["name"] for row in await frame.to_list())


async def test_a_frame_of_the_root_reads_the_whole_family(animals):
    assert await names(Frame(Animal)) == ["animal", "cat", "dog", "puppy"]


async def test_a_frame_of_a_child_reads_the_child_and_its_children_only(
    animals,
):
    assert await names(Frame(Dog)) == ["dog", "puppy"]


async def test_a_frame_of_a_leaf_reads_its_own_rows_only(animals):
    assert await names(Frame(Cat)) == ["cat"]
    assert await names(Frame(Puppy)) == ["puppy"]


async def test_a_frame_from_find_keeps_the_class_of_the_find(animals):
    assert await names(Dog.find().frame()) == ["dog"]
    assert await names(Animal.find(with_children=True).frame()) == [
        "animal",
        "cat",
        "dog",
        "puppy",
    ]


async def test_a_frame_of_a_root_reads_the_rows_without_a_class_key(
    animals,
):
    await Animal.get_pymongo_collection().insert_one({"name": "old row"})
    assert Frame(Animal).get_aggregation_pipeline() == []
    assert await names(Frame(Animal)) == [
        "animal",
        "cat",
        "dog",
        "old row",
        "puppy",
    ]


async def test_a_frame_of_a_member_reads_its_own_rows_only(pets):
    assert await names(Frame(Tomcat)) == ["kit", "tom"]
    assert await Frame(Tomcat).count().to_list() == [{"count": 2}]


async def test_find_of_a_member_reads_its_own_rows_as_the_base_line(pets):
    assert sorted(c.name for c in await Tomcat.find().to_list()) == [
        "kit",
        "tom",
    ]


async def test_a_frame_of_a_root_model_takes_the_class_filter(vehicles):
    rows = await Vehicle.find_all(with_children=True).frame().to_list()
    assert len(rows) == 2


async def test_a_frame_of_a_child_takes_the_class_filter(vehicles):
    rows = await Car.find_all().frame().to_list()
    assert [r["color"] for r in rows] == ["red"]


async def test_the_class_id_is_a_column_and_can_be_grouped_on(vehicles):
    frame = (
        Vehicle.find_all(with_children=True)
        .frame()
        .group_by("_class_id")
        .agg(n=agg.Count())
    )
    rows = await frame.sort("_class_id").to_list()
    assert [r["_class_id"] for r in rows] == [
        "Vehicle.Bicycle",
        "Vehicle.Car",
    ]
    assert frame.columns == ["_class_id", "n"]


async def test_the_columns_of_a_leaf_model_match_a_row(vehicles):
    frame = Bicycle.find_all(with_children=True).frame()
    row = (await frame.to_list())[0]
    assert sorted(frame.columns) == sorted(row)


async def test_a_class_key_with_another_name_is_a_column(database):
    await Scooter(color="x", wheels=2).insert()
    frame = Scooter.find_all().frame()
    row = (await frame.to_list())[0]
    assert "type" in frame.columns
    assert row["type"] == "two-wheeler"
    assert sorted(frame.columns) == sorted(row)


async def test_a_root_model_does_not_know_its_columns_but_takes_child_fields(
    vehicles,
):
    frame = Vehicle.find_all(with_children=True).frame()
    assert frame.columns is None
    # a field of a child is not a typo
    rows = await frame.select("color", "body").to_list()
    assert len(rows) == 2


def test_a_typo_is_still_refused_on_a_root_model(vehicles):
    with pytest.raises(QueryError, match="did you mean"):
        Vehicle.find_all(with_children=True).frame().select("colr")


def test_the_columns_are_known_again_after_a_group(vehicles):
    frame = (
        Vehicle.find_all(with_children=True)
        .frame()
        .group_by("color")
        .agg(n=agg.Count())
    )
    assert frame.columns == ["color", "n"]

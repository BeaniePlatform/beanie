"""A class family has one class key, set on the root and inherited by every
child, also by a child that declares its own `Settings` for a `class_value`.
A child that names another class key than its root is refused at init."""

import pytest

from beanie import Document
from beanie.exceptions import InitError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Animal(Document):
    name: str = ""

    class Settings:
        is_root = True
        class_key = "_t"


class Dog(Animal):
    class Settings:
        class_value = "dog"


class Cat(Animal):
    lives: int = 9


class Bird(Document):
    name: str = ""

    class Settings:
        is_root = True
        class_key = "_t"


class Parrot(Bird):
    class Settings:
        class_value = "parrot"
        class_key = "kind"


class Finch(Bird):
    class Settings:
        class_value = "finch"
        class_key = "_t"


class Vehicle(Document):
    name: str = ""

    class Settings:
        is_root = True


class Car(Vehicle):
    class Settings:
        class_value = "car"


async def test_a_child_with_its_own_settings_stores_the_key_of_the_root():
    async with init(Animal, Dog, Cat):
        dog = await Dog(name="rex").insert()
        cat = await Cat(name="tom").insert()
        collection = Animal.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": dog.id}))["_t"] == "dog"
        assert "_class_id" not in await collection.find_one({"_id": dog.id})
        assert (await collection.find_one({"_id": cat.id}))[
            "_t"
        ] == "Animal.Cat"


async def test_every_class_of_the_family_names_the_same_class_key():
    async with init(Animal, Dog, Cat):
        for model in (Animal, Dog, Cat):
            assert str(model.beanie_family.class_key) == "_t"


async def test_a_query_by_the_class_key_of_the_child_finds_the_child():
    async with init(Animal, Dog, Cat):
        await Dog(name="rex").insert()
        await Cat(name="tom").insert()
        found = await Animal.find(
            Dog.beanie_family.class_key == "dog", with_children=True
        ).to_list()
        assert [type(item) for item in found] == [Dog]


async def test_a_read_through_the_root_gives_the_child_class():
    async with init(Animal, Dog, Cat):
        await Dog(name="rex").insert()
        found = await Animal.find(with_children=True).to_list()
        assert [type(item) for item in found] == [Dog]


async def test_a_child_with_another_class_key_than_its_root_is_refused():
    with pytest.raises(InitError) as caught:
        async with init(Bird, Parrot):
            pass
    message = str(caught.value)
    assert "Parrot" in message
    assert "Bird" in message
    assert "'kind'" in message
    assert "'_t'" in message
    assert caught.value.beanie_hint


async def test_a_child_that_repeats_the_class_key_of_the_root_is_accepted():
    async with init(Bird, Finch):
        finch = await Finch(name="tweety").insert()
        collection = Bird.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": finch.id}))["_t"] == "finch"


async def test_a_family_with_no_class_key_anywhere_keeps_the_default():
    async with init(Vehicle, Car):
        car = await Car(name="mini").insert()
        collection = Vehicle.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": car.id}))[
            "_class_id"
        ] == "car"
        assert str(Car.beanie_family.class_key) == "_class_id"


class Plant(Document):
    name: str = ""

    class Settings:
        is_root = True
        class_key = "_t"


class Tree(Plant):
    class Settings:
        class_value = "tree"


class Oak(Tree):
    height: int = 0


class KeyMixin:
    class Settings:
        class_key = "_t"


class OtherKeyMixin:
    class Settings:
        class_key = "kind"


class Machine(Document):
    name: str = ""

    class Settings(KeyMixin.Settings):
        is_root = True


class Engine(Machine):
    class Settings(KeyMixin.Settings):
        class_value = "engine"


class Pump(Machine):
    class Settings(OtherKeyMixin.Settings):
        class_value = "pump"


class Truck(Vehicle):
    class Settings:
        class_key = "kind"


class Owl(Bird):
    class Settings:
        class_key = "_class_id"


def _built_key() -> str:
    return "".join(["_", "k"])


class Fish(Document):
    name: str = ""

    class Settings:
        is_root = True
        class_key = _built_key()


class Trout(Fish):
    class Settings:
        class_value = "trout"
        class_key = _built_key()


async def test_a_deep_chain_stores_the_key_of_the_root_and_reads_back():
    async with init(Plant, Tree, Oak):
        tree = await Tree(name="a").insert()
        oak = await Oak(name="b").insert()
        collection = Plant.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": tree.id}))["_t"] == "tree"
        assert (await collection.find_one({"_id": oak.id}))["_t"] == (
            "tree.Oak"
        )
        found = await Plant.find(with_children=True).sort("name").to_list()
        assert [type(item) for item in found] == [Tree, Oak]
        for model in (Plant, Tree, Oak):
            assert str(model.beanie_family.class_key) == "_t"


async def test_the_key_is_inherited_when_the_child_is_set_up_first():
    async with init(Dog, Animal, Cat):
        dog = await Dog(name="rex").insert()
        collection = Animal.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": dog.id}))["_t"] == "dog"
        assert str(Dog.beanie_family.class_key) == "_t"


async def test_the_key_is_inherited_when_the_root_is_not_in_the_list():
    async with init(Dog):
        dog = await Dog(name="rex").insert()
        collection = Dog.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": dog.id}))["_t"] == "dog"


async def test_a_settings_class_from_a_mixin_with_the_same_key_works():
    async with init(Machine, Engine):
        engine = await Engine(name="v8").insert()
        collection = Machine.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": engine.id}))["_t"] == (
            "engine"
        )


async def test_a_settings_class_from_a_mixin_with_another_key_is_refused():
    with pytest.raises(InitError) as caught:
        async with init(Machine, Pump):
            pass
    assert "Pump" in str(caught.value)
    assert "'kind'" in str(caught.value)


async def test_a_child_that_sets_a_key_under_a_root_without_one_is_refused():
    with pytest.raises(InitError) as caught:
        async with init(Vehicle, Truck):
            pass
    assert "root Vehicle uses '_class_id'" in str(caught.value)
    assert "set it on Vehicle.Settings only" in caught.value.beanie_hint


async def test_a_child_that_sets_the_default_key_under_another_root_is_refused():
    with pytest.raises(InitError) as caught:
        async with init(Bird, Owl):
            pass
    assert "Owl" in str(caught.value)
    assert "'_class_id'" in str(caught.value)


async def test_a_key_equal_in_value_but_another_object_is_accepted():
    async with init(Fish, Trout):
        trout = await Trout(name="t").insert()
        collection = Fish.beanie_model.pymongo_collection()
        assert (await collection.find_one({"_id": trout.id}))["_k"] == "trout"


async def test_rows_under_the_old_key_are_read_as_root_until_they_are_renamed():
    """The recipe of the changelog: rename `_class_id` to the key of the
    root, once, through the collection of the model. Before the rename the row
    has no `_t` key, so by row 1079 A it is read as the root class (`Animal`),
    not as `Dog`."""
    async with init(Animal, Dog, Cat):
        collection = Animal.beanie_model.pymongo_collection()
        await collection.insert_one({"name": "old", "_class_id": "dog"})
        assert await Dog.find().to_list() == []
        before = await Animal.find(with_children=True).to_list()
        assert [type(item) for item in before] == [Animal]
        await collection.update_many(
            {"_class_id": {"$exists": True}},
            {"$rename": {"_class_id": "_t"}},
        )
        found = await Animal.find(with_children=True).to_list()
        assert [type(item) for item in found] == [Dog]

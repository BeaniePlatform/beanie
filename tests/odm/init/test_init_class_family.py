"""Class families set up by `init_beanie`: root declaration, shared collection,
class id inheritance, ordering, unlisted parents, rollback on bad settings, and
refusal to attach a child to an uninitialized class."""

import pytest
from pydantic import BaseModel

from beanie import Document, init_beanie
from beanie.exceptions import CollectionNotInitializedError, ModelError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


@pytest.fixture
async def database():
    async with scratch_database("class_family") as database:
        yield database


async def stored_class_ids(database, collection: str) -> list[str | None]:
    rows = database[collection].find({})
    return sorted([row.get("_class_id") async for row in rows], key=str)


async def test_the_document_base_class_alone_is_accepted(database):
    result = await init_beanie(database=database, document_models=[Document])
    assert result.document_models == [Document]
    assert Document.beanie_family.class_id is None


async def test_plain_pydantic_bases_only_add_fields(database):
    class NoteMixin(BaseModel):
        note: str = "plain"

    class Entry(NoteMixin, Document):
        pass

    await init_beanie(database=database, document_models=[Entry])
    saved = await Entry().insert()

    found = await Entry.get(saved.id)
    assert found is not None
    assert found.note == "plain"
    assert Entry.beanie_family.class_id is None
    assert Entry.beanie_family.parent is None


async def test_without_is_root_every_class_has_its_own_collection(database):
    class Plain(Document):
        pass

    class PlainChild(Plain):
        pass

    await init_beanie(database=database, document_models=[Plain, PlainChild])

    assert Plain.beanie_model.collection_name == "Plain"
    assert PlainChild.beanie_model.collection_name == "PlainChild"
    assert Plain.beanie_family.class_id is None
    assert PlainChild.beanie_family.class_id is None
    assert PlainChild.beanie_family.parent is None


async def test_class_value_is_ignored_outside_a_family(database):
    class Lonely(Document):
        class Settings:
            class_value = "ignored"

    await init_beanie(database=database, document_models=[Lonely])
    await Lonely().insert()

    assert Lonely.beanie_family.class_id is None
    assert await stored_class_ids(database, "Lonely") == [None]


async def test_root_makes_a_family_with_its_own_collection(database):
    class Vehicle(Document):
        class Settings:
            is_root = True

    class Car(Vehicle):
        pass

    await init_beanie(database=database, document_models=[Vehicle, Car])

    assert Vehicle.beanie_model.collection_name == "Vehicle"
    assert Car.beanie_model.collection_name == "Vehicle"
    assert Vehicle.beanie_family.class_id == "Vehicle"
    assert Car.beanie_family.class_id == "Vehicle.Car"


async def test_root_collection_follows_settings_name_and_ignores_child_name(
    database,
):
    class Vehicle(Document):
        class Settings:
            is_root = True
            name = "fleet"

    class Car(Vehicle):
        class Settings:
            name = "ignored_by_members"

    await init_beanie(database=database, document_models=[Vehicle, Car])
    await Car().insert()

    assert Car.beanie_model.collection_name == "fleet"
    assert await database["fleet"].count_documents({}) == 1


async def test_root_may_declare_its_own_class_value(database):
    class Animal(Document):
        class Settings:
            is_root = True
            class_value = "animal"

    class Dog(Animal):
        pass

    await init_beanie(database=database, document_models=[Animal, Dog])

    assert Animal.beanie_family.class_id == "animal"
    assert Dog.beanie_family.class_id == "animal.Dog"


async def test_ids_of_deeper_levels_are_built_from_the_parent(database):
    class Vehicle(Document):
        class Settings:
            is_root = True

    class Car(Vehicle):
        pass

    class Bus(Car):
        pass

    await init_beanie(database=database, document_models=[Vehicle, Car, Bus])

    assert Bus.beanie_family.class_id == "Vehicle.Car.Bus"
    assert set(Vehicle.beanie_family.children) == {
        "Vehicle.Car",
        "Vehicle.Car.Bus",
    }
    assert set(Car.beanie_family.children) == {"Vehicle.Car.Bus"}
    assert dict(Bus.beanie_family.children) == {}
    assert Bus.beanie_family.parent is Car
    assert Car.beanie_family.parent is Vehicle
    assert Vehicle.beanie_family.parent is None
    assert Bus.beanie_family.root is Vehicle


async def test_own_class_value_replaces_the_built_id(database):
    class Animal(Document):
        class Settings:
            is_root = True
            class_value = "animal"

    class Dog(Animal):
        class Settings:
            class_value = "dog"

    class Puppy(Dog):
        pass

    await init_beanie(database=database, document_models=[Animal, Dog, Puppy])

    assert Dog.beanie_family.class_id == "dog"
    assert Puppy.beanie_family.class_id == "dog.Puppy"
    assert set(Animal.beanie_family.children) == {"dog", "dog.Puppy"}


async def test_the_empty_text_is_a_real_class_value(database):
    class RootItem(Document):
        class Settings:
            is_root = True

    class BlankItem(RootItem):
        class Settings:
            class_value = ""

    class UnderBlank(BlankItem):
        pass

    await init_beanie(
        database=database, document_models=[RootItem, BlankItem, UnderBlank]
    )

    assert BlankItem.beanie_family.class_id == ""
    assert UnderBlank.beanie_family.class_id == ".UnderBlank"


async def test_a_parent_value_is_not_carried_by_a_settings_subclass(database):
    class Animal(Document):
        class Settings:
            is_root = True

    class Dog(Animal):
        class Settings:
            class_value = "dog"

    class Puppy(Dog):
        pass

    class Hound(Dog):
        class Settings(Dog.Settings):
            pass

    class Terrier(Dog):
        class Settings:
            is_root = False

    await init_beanie(
        database=database,
        document_models=[Animal, Dog, Puppy, Hound, Terrier],
    )

    assert Puppy.beanie_family.class_id == "dog.Puppy"
    assert Hound.beanie_family.class_id == "dog.Hound"
    assert Terrier.beanie_family.class_id == "dog.Terrier"


async def test_member_with_its_own_value_in_a_settings_subclass(database):
    class Animal(Document):
        class Settings:
            is_root = True

    class Dog(Animal):
        class Settings:
            class_value = "dog"

    class Husky(Dog):
        class Settings(Dog.Settings):
            class_value = "husky"

    await init_beanie(database=database, document_models=[Animal, Dog, Husky])

    assert Husky.beanie_family.class_id == "husky"


async def test_is_root_below_a_family_member_is_not_a_new_family(database):
    class Vehicle(Document):
        class Settings:
            is_root = True

    class Car(Vehicle):
        class Settings:
            is_root = True

    await init_beanie(database=database, document_models=[Vehicle, Car])

    assert Car.beanie_model.collection_name == "Vehicle"
    assert Car.beanie_family.parent is Vehicle
    assert Car.beanie_family.class_id == "Vehicle.Car"


async def test_a_root_below_a_plain_parent_is_its_own_family(database):
    class Plain(Document):
        pass

    class Top(Plain):
        class Settings:
            is_root = True

    class Leaf(Top):
        pass

    await init_beanie(database=database, document_models=[Plain, Top, Leaf])

    assert Plain.beanie_family.class_id is None
    assert Plain.beanie_model.collection_name == "Plain"
    assert Top.beanie_family.class_id == "Top"
    assert Top.beanie_family.parent is None
    assert Leaf.beanie_family.class_id == "Top.Leaf"
    assert Leaf.beanie_model.collection_name == "Top"


@pytest.mark.parametrize("order", ["children_first", "parents_first"])
async def test_the_order_of_the_list_does_not_matter(database, order):
    class Vehicle(Document):
        class Settings:
            is_root = True

    class Car(Vehicle):
        pass

    class Bus(Car):
        pass

    models = [Vehicle, Car, Bus]
    if order == "children_first":
        models.reverse()

    await init_beanie(database=database, document_models=models)

    assert Vehicle.beanie_family.class_id == "Vehicle"
    assert Car.beanie_family.class_id == "Vehicle.Car"
    assert Bus.beanie_family.class_id == "Vehicle.Car.Bus"
    assert set(Vehicle.beanie_family.children) == {
        "Vehicle.Car",
        "Vehicle.Car.Bus",
    }


async def test_a_parent_that_is_not_listed_is_set_up_too(database):
    class Vehicle(Document):
        class Settings:
            is_root = True

    class Car(Vehicle):
        pass

    await init_beanie(database=database, document_models=[Car])

    assert Vehicle.beanie_family.class_id == "Vehicle"
    assert Car.beanie_family.parent is Vehicle
    assert Car.beanie_model.collection_name == "Vehicle"
    assert "Vehicle.Car" in Vehicle.beanie_family.children


async def test_the_same_class_listed_twice_is_done_once(database):
    class Vehicle(Document):
        class Settings:
            is_root = True

    class Car(Vehicle):
        pass

    await init_beanie(
        database=database, document_models=[Vehicle, Car, Car, Vehicle]
    )

    assert list(Vehicle.beanie_family.children) == ["Vehicle.Car"]


async def test_reads_give_back_the_class_that_was_stored(database):
    class Vehicle(Document):
        wheels: int = 0

        class Settings:
            is_root = True

    class Car(Vehicle):
        pass

    class Bicycle(Vehicle):
        pass

    await init_beanie(
        database=database, document_models=[Vehicle, Car, Bicycle]
    )
    await Vehicle(wheels=1).insert()
    await Car(wheels=4).insert()
    await Bicycle(wheels=2).insert()

    everything = await Vehicle.find(with_children=True).to_list()
    own = await Vehicle.find().to_list()
    cars = await Car.find().to_list()

    assert sorted(type(item).__name__ for item in everything) == [
        "Bicycle",
        "Car",
        "Vehicle",
    ]
    assert [type(item) for item in own] == [Vehicle]
    assert [type(item) for item in cars] == [Car]
    assert await stored_class_ids(database, "Vehicle") == [
        "Vehicle",
        "Vehicle.Bicycle",
        "Vehicle.Car",
    ]


async def test_a_listed_class_gets_the_database_it_was_given(database):
    class Thing(Document):
        pass

    await init_beanie(database=database, document_models=[Thing])

    assert Thing.get_pymongo_database() is database
    assert Thing.get_pymongo_collection().name == "Thing"


async def test_a_child_with_a_bad_setting_reports_it_and_rolls_back(database):
    class Vehicle(Document):
        class Settings:
            is_root = True

    class Car(Vehicle):
        class Settings:
            use_state_managment = True

    with pytest.raises(ModelError, match="use_state_managment") as caught:
        await init_beanie(database=database, document_models=[Vehicle, Car])

    assert "Car" in str(caught.value)
    assert "use_state_management" in str(caught.value)
    assert "strict_settings=False" in caught.value.beanie_hint
    assert Vehicle.beanie_family.class_id is None
    assert dict(Vehicle.beanie_family.children) == {}


def test_a_class_that_is_not_set_up_refuses_a_child():
    class Lonely(Document):
        pass

    class Other(Document):
        pass

    with pytest.raises(CollectionNotInitializedError) as caught:
        Lonely._add_child("Other", Other)

    assert str(caught.value) == "Lonely is not set up."
    assert caught.value.beanie_hint == (
        "Call init_beanie with Lonely in document_models first. "
        "A subclass is set up on its own, not with its parent."
    )

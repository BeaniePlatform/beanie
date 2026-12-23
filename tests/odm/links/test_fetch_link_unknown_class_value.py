"""fetch_link() and Link fetch methods raise UnknownClassValueError when a
linked row carries an unknown class value, matching find(..., fetch_links=True)
(row 1078 A / F31)."""

import pytest
from bson import DBRef, ObjectId

from beanie import Document
from beanie.exceptions import UnknownClassValueError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Animal(Document):
    name: str

    class Settings:
        is_root = True


class Dog(Animal):
    breed: str = "mutt"


class Cat(Animal):
    indoor: bool = True


class Owner(Document):
    label: str
    pet: Link[Animal]
    backup_pet: Link[Animal] | None = None
    pets: list[Link[Animal]] = []


class Trainer(Document):
    label: str
    dog: Link[Dog]
    other_dog: Link[Dog] | None = None


class Vehicle(Document):
    label: str

    class Settings:
        is_root = True
        class_key = "kind"


class Car(Vehicle):
    doors: int = 4


class Driver(Document):
    name: str
    car: Link[Vehicle]


class SoftAnimal(Document):
    name: str

    class Settings:
        is_root = True
        use_soft_delete = True


class SoftDog(SoftAnimal):
    breed: str = "mutt"


class SoftOwner(Document):
    label: str
    pet: Link[SoftAnimal]


async def test_fetch_link_single_raises_on_unknown_class_value():
    async with init(Animal, Dog, Owner):
        ghost_id = ObjectId()
        missing_id = ObjectId()
        animal_collection = Animal.get_pymongo_collection()
        await animal_collection.insert_one(
            {"_id": ghost_id, "_class_id": "GhostAnimal", "name": "phantom"}
        )
        owner = await Owner(
            label="alice",
            pet=Link(
                DBRef(Animal.beanie_model.collection_name, ghost_id), Animal
            ),
            backup_pet=Link(
                DBRef(Animal.beanie_model.collection_name, missing_id), Animal
            ),
        ).insert()

        # Baseline: find(..., fetch_links=True) raises UnknownClassValueError
        with pytest.raises(UnknownClassValueError):
            await Owner.find(Owner.id == owner.id, fetch_links=True).to_list()

        loaded = await Owner.get(owner.id)
        assert loaded is not None

        # A genuinely missing target still leaves the Link untouched
        await loaded.fetch_link(Owner.backup_pet)
        assert isinstance(loaded.backup_pet, Link)

        # An unknown _class_id raises UnknownClassValueError with details + hint
        with pytest.raises(UnknownClassValueError) as caught:
            await loaded.fetch_link(Owner.pet)

        assert "GhostAnimal" in str(caught.value)
        assert "_class_id" in str(caught.value)
        assert caught.value.beanie_hint
        assert caught.value.field == "_class_id"

        # Direct Link.fetch() also raises
        assert isinstance(loaded.pet, Link)
        with pytest.raises(UnknownClassValueError) as direct:
            await loaded.pet.fetch()
        assert "GhostAnimal" in str(direct.value)
        assert direct.value.beanie_hint


async def test_fetch_link_list_raises_on_unknown_class_value():
    async with init(Animal, Dog, Owner):
        good_dog = await Dog(name="rex", breed="shepherd").insert()
        ghost_id = ObjectId()
        await Animal.get_pymongo_collection().insert_one(
            {"_id": ghost_id, "_class_id": "GhostAnimal", "name": "phantom"}
        )
        owner = await Owner(
            label="bob",
            pet=good_dog,
            pets=[
                good_dog,
                Link(
                    DBRef(Animal.beanie_model.collection_name, ghost_id),
                    Animal,
                ),
            ],
        ).insert()

        loaded = await Owner.get(owner.id)
        assert loaded is not None

        # Valid single link still resolves to the subclass instance
        await loaded.fetch_link(Owner.pet)
        assert type(loaded.pet) is Dog
        assert loaded.pet.name == "rex"

        # List containing an unknown _class_id raises UnknownClassValueError
        with pytest.raises(UnknownClassValueError) as caught:
            await loaded.fetch_link(Owner.pets)

        assert "GhostAnimal" in str(caught.value)
        assert caught.value.beanie_hint

        with pytest.raises(UnknownClassValueError) as direct:
            await Link.fetch_many(loaded.pets)
        assert "GhostAnimal" in str(direct.value)
        assert direct.value.beanie_hint


async def test_fetch_link_subclass_target_raises_on_unknown_class_value():
    async with init(Animal, Dog, Cat, Trainer):
        cat = await Cat(name="whiskers", indoor=True).insert()
        ghost_id = ObjectId()
        await Animal.get_pymongo_collection().insert_one(
            {"_id": ghost_id, "_class_id": "GhostDog", "name": "shadow"}
        )
        trainer = await Trainer(
            label="carol",
            dog=Link(
                DBRef(Animal.beanie_model.collection_name, ghost_id), Dog
            ),
            other_dog=Link(
                DBRef(Animal.beanie_model.collection_name, cat.id), Dog
            ),
        ).insert()

        loaded = await Trainer.get(trainer.id)
        assert loaded is not None

        # A known non-Dog member of the same family is not an unknown class
        # value: fetch_link leaves the Link unfetched instead of raising.
        await loaded.fetch_link(Trainer.other_dog)
        assert isinstance(loaded.other_dog, Link)

        with pytest.raises(UnknownClassValueError) as caught:
            await loaded.fetch_link(Trainer.dog)

        assert "GhostDog" in str(caught.value)
        assert caught.value.beanie_hint


async def test_fetch_link_non_hashable_class_value_raises():
    async with init(Animal, Dog, Owner):
        bad_id = ObjectId()
        await Animal.get_pymongo_collection().insert_one(
            {"_id": bad_id, "_class_id": ["not", "hashable"], "name": "bad"}
        )
        owner = await Owner(
            label="dave",
            pet=Link(
                DBRef(Animal.beanie_model.collection_name, bad_id), Animal
            ),
        ).insert()

        loaded = await Owner.get(owner.id)
        assert loaded is not None

        with pytest.raises(UnknownClassValueError) as caught:
            await loaded.fetch_link(Owner.pet)

        assert "_class_id" in str(caught.value)
        assert caught.value.beanie_hint


async def test_fetch_link_custom_class_key_raises_on_unknown_value():
    async with init(Vehicle, Car, Driver):
        ghost_id = ObjectId()
        await Vehicle.get_pymongo_collection().insert_one(
            {"_id": ghost_id, "kind": "Hovercraft", "label": "future"}
        )
        driver = await Driver(
            name="eve",
            car=Link(
                DBRef(Vehicle.beanie_model.collection_name, ghost_id), Vehicle
            ),
        ).insert()

        loaded = await Driver.get(driver.id)
        assert loaded is not None

        with pytest.raises(UnknownClassValueError) as caught:
            await loaded.fetch_link(Driver.car)

        assert "Hovercraft" in str(caught.value)
        assert "kind" in str(caught.value)
        assert caught.value.beanie_hint
        assert caught.value.field == "kind"


async def test_fetch_link_soft_deleted_unknown_class_respects_with_deleted():
    async with init(SoftAnimal, SoftDog, SoftOwner):
        ghost_id = ObjectId()
        deleted_key = SoftAnimal.beanie_model.settings.deleted_key
        assert deleted_key is not None
        await SoftAnimal.get_pymongo_collection().insert_one(
            {
                "_id": ghost_id,
                "_class_id": "GhostSoftAnimal",
                "name": "deleted_phantom",
                deleted_key: "2026-01-01T00:00:00Z",
            }
        )
        owner = await SoftOwner(
            label="frank",
            pet=Link(
                DBRef(SoftAnimal.beanie_model.collection_name, ghost_id),
                SoftAnimal,
            ),
        ).insert()

        loaded = await SoftOwner.get(owner.id)
        assert loaded is not None

        # Hidden soft-deleted row is treated as missing when with_deleted=False
        await loaded.fetch_link(SoftOwner.pet)
        assert isinstance(loaded.pet, Link)

        # With with_deleted=True, the unknown _class_id is visible and raises
        with pytest.raises(UnknownClassValueError) as caught:
            await loaded.fetch_link(SoftOwner.pet, with_deleted=True)
        assert "GhostSoftAnimal" in str(caught.value)
        assert caught.value.beanie_hint

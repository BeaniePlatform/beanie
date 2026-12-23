"""Guard against a non-family Document subclass silently moving to a new
collection when an ancestor Document declares Settings.name (UP-208, #1353 A)."""

import pytest

from beanie import Document
from beanie.auth import User
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    InitError,
)
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.feature


# --- Parent with Settings.name, non-family children omitting Settings.name ---


class Garage(Document):
    capacity: int = 1

    class Settings:
        name = "garages"


class BigGarage(Garage):
    floors: int = 2


class InheritedSettingsGarage(Garage):
    heated: bool = True

    class Settings(Garage.Settings):
        use_revision = True


class OwnOptionsGarage(Garage):
    automated: bool = False

    class Settings:
        use_revision = True


class EmptyNameGarage(Garage):
    stalls: int = 3

    class Settings:
        name = ""


class NoneNameGarage(Garage):
    stalls: int = 4

    class Settings:
        name = None


class RootChildGarage(Garage):
    wings: int = 2

    class Settings:
        is_root = True


class PrivateGarage(Garage):
    owner: str = "alex"

    class Settings:
        name = "private_garages"


# --- Dedicated pair for clean rollback verification ---


class RollbackGarage(Document):
    capacity: int = 1

    class Settings:
        name = "rollback_garages"


class RollbackBigGarage(RollbackGarage):
    floors: int = 2


# --- Multi-level inheritance ---


class Depot(Document):
    region: str = "north"

    class Settings:
        name = "depots"


class RegionalDepot(Depot):
    hub: str = "central"


class LocalDepot(RegionalDepot):
    aisles: int = 4


class Warehouse(Document):
    zone: str = "east"

    class Settings:
        name = "warehouses"


class ColdWarehouse(Warehouse):
    celsius: int = 2

    class Settings:
        name = "cold_warehouses"


class FrozenWarehouse(ColdWarehouse):
    deep_freeze: bool = True


# --- Polymorphic is_root family ---


class Vehicle(Document):
    color: str = "silver"

    class Settings:
        name = "vehicles"
        is_root = True


class Car(Vehicle):
    doors: int = 4


class ElectricCar(Car):
    range_km: int = 400


# --- Parent without Settings.name ---


class PlainNote(Document):
    title: str = "untitled"


class TaggedNote(PlainNote):
    tag: str = "general"


# --- Auth base model boundary (#1094 A vs #1353 A) ---


class AuthMember(User):
    tier: str = "free"


class NamedAuthMember(User):
    tier: str = "pro"

    class Settings:
        name = "named_auth_members"


class SubNamedAuthMember(NamedAuthMember):
    region: str = "eu"


def _assert_missing_name_error(
    exc: InitError,
    *,
    child_name: str,
    ancestor_name: str,
) -> None:
    assert isinstance(exc, BeanieError)
    message = str(exc)
    hint = exc.beanie_hint or ""
    assert child_name in message
    assert ancestor_name in message
    assert "Settings.name" in message
    assert "collection" in message.lower()
    assert child_name in hint
    assert ancestor_name in hint
    assert "Settings.name" in hint
    assert "is_root = True" in hint


async def test_subclass_omitting_settings_name_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(Garage, BigGarage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="BigGarage",
        ancestor_name="Garage",
    )


async def test_subclass_alone_in_init_raises_init_error_when_parent_has_name():
    with pytest.raises(InitError) as caught:
        async with init(BigGarage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="BigGarage",
        ancestor_name="Garage",
    )


async def test_child_before_parent_in_document_models_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(BigGarage, Garage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="BigGarage",
        ancestor_name="Garage",
    )


async def test_parent_inited_earlier_then_child_in_second_call_raises_init_error():
    async with scratch_database("subclass_guard_prior") as db:
        await init_on(db, Garage)
        await Garage(capacity=5).insert()

        with pytest.raises(InitError) as caught:
            await init_on(db, BigGarage)

        _assert_missing_name_error(
            caught.value,
            child_name="BigGarage",
            ancestor_name="Garage",
        )
        assert await Garage.find().count() == 1


async def test_failed_init_rolls_back_parent_and_creates_no_collections():
    async with scratch_database("subclass_guard_rollback") as db:
        with pytest.raises(InitError) as caught:
            await init_on(db, RollbackGarage, RollbackBigGarage)

        _assert_missing_name_error(
            caught.value,
            child_name="RollbackBigGarage",
            ancestor_name="RollbackGarage",
        )
        with pytest.raises(CollectionNotInitializedError):
            RollbackGarage.get_pymongo_collection()
        assert await db.list_collection_names() == []


async def test_subclass_inheriting_parent_settings_without_own_name_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(Garage, InheritedSettingsGarage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="InheritedSettingsGarage",
        ancestor_name="Garage",
    )


async def test_subclass_with_own_settings_but_no_name_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(Garage, OwnOptionsGarage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="OwnOptionsGarage",
        ancestor_name="Garage",
    )


async def test_subclass_with_empty_settings_name_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(Garage, EmptyNameGarage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="EmptyNameGarage",
        ancestor_name="Garage",
    )


async def test_subclass_with_none_settings_name_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(Garage, NoneNameGarage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="NoneNameGarage",
        ancestor_name="Garage",
    )


async def test_subclass_with_is_root_but_no_name_under_named_parent_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(Garage, RootChildGarage):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="RootChildGarage",
        ancestor_name="Garage",
    )


async def test_multilevel_grandchild_without_name_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(LocalDepot):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="RegionalDepot",
        ancestor_name="Depot",
    )


async def test_multilevel_grandchild_of_named_middle_raises_init_error():
    with pytest.raises(InitError) as caught:
        async with init(Warehouse, ColdWarehouse, FrozenWarehouse):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="FrozenWarehouse",
        ancestor_name="ColdWarehouse",
    )


async def test_subclass_omitting_settings_name_raises_in_fast_start():
    with pytest.raises(InitError) as caught:
        async with init(Garage, BigGarage, fast_start=True):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="BigGarage",
        ancestor_name="Garage",
    )


async def test_subclass_with_own_settings_name_succeeds_and_uses_own_collection():
    async with init(Garage, PrivateGarage):
        assert Garage.beanie_model.collection_name == "garages"
        assert PrivateGarage.beanie_model.collection_name == "private_garages"

        await Garage(capacity=10).insert()
        await PrivateGarage(capacity=2, owner="sam").insert()

        assert await Garage.find().count() == 1
        assert await PrivateGarage.find().count() == 1
        stored = await PrivateGarage.find_one(PrivateGarage.owner == "sam")
        assert stored is not None
        assert stored.capacity == 2


async def test_subclass_of_is_root_parent_succeeds_and_shares_collection():
    async with init(Vehicle, Car, ElectricCar):
        assert Vehicle.beanie_model.collection_name == "vehicles"
        assert Car.beanie_model.collection_name == "vehicles"
        assert ElectricCar.beanie_model.collection_name == "vehicles"

        await Vehicle(color="white").insert()
        await Car(color="red", doors=2).insert()
        await ElectricCar(color="blue", doors=4, range_km=520).insert()

        assert await Vehicle.find(with_children=True).count() == 3
        assert await Car.find().count() == 1
        assert await ElectricCar.find().count() == 1


async def test_subclass_of_parent_without_settings_name_succeeds():
    async with init(PlainNote, TaggedNote):
        assert PlainNote.beanie_model.collection_name == "PlainNote"
        assert TaggedNote.beanie_model.collection_name == "TaggedNote"

        await PlainNote(title="first").insert()
        await TaggedNote(title="second", tag="work").insert()

        assert await PlainNote.find().count() == 1
        assert await TaggedNote.find().count() == 1


async def test_auth_user_subclass_keeps_default_collection_and_named_child_is_guarded():
    async with init(AuthMember):
        assert User.beanie_model.collection_name == "auth_users"
        assert AuthMember.beanie_model.collection_name == "AuthMember"

    with pytest.raises(InitError) as caught:
        async with init(NamedAuthMember, SubNamedAuthMember):
            pass

    _assert_missing_name_error(
        caught.value,
        child_name="SubNamedAuthMember",
        ancestor_name="NamedAuthMember",
    )

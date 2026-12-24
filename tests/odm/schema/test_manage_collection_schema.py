"""Feature tests for manage_schema during initialization and add_database:
default off, Settings.manage_schema precedence, collMod updates, skipped
collections (views, time series, untranslatable types), inheritance families,
permission error hints, fast_start conflict, and extra databases."""

from typing import Annotated, Any

import pytest
from pydantic import BaseModel, ConfigDict
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure, WriteError

from beanie import Document, View
from beanie.database import add_database
from beanie.exceptions import InitError, NotSupportedError
from beanie.fields import Indexed
from beanie.settings import TimeSeriesConfig
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class Member(Document):
    name: str
    age: int = 0


class OptOutRecord(Document):
    name: str

    class Settings:
        manage_schema = False


class OptInRecord(Document):
    name: str

    class Settings:
        manage_schema = True


class TupleRecord(Document):
    pair: tuple[int, str] = (1, "a")


class TelemetryEvent(Document):
    reading: int = 0

    class Settings:
        timeseries = TimeSeriesConfig(time_field="recorded_at")


class Vehicle(Document):
    model_config = ConfigDict(protected_namespaces=())
    model_name: str

    class Settings:
        is_root = True


class CargoTruck(Vehicle):
    payload_tons: int = 0


class UnmanagedRoot(Document):
    model_config = ConfigDict(protected_namespaces=())
    model_name: str

    class Settings:
        is_root = True
        manage_schema = False


class ManagedChild(UnmanagedRoot):
    payload_tons: int = 0

    class Settings:
        manage_schema = True


class ManagedRoot(Document):
    model_name: str

    class Settings:
        is_root = True
        manage_schema = True


class UnmanagedChild(ManagedRoot):
    payload_tons: int = 0

    class Settings:
        manage_schema = False


class MemberView(View):
    name: str

    class Settings:
        source = Member
        pipeline = [{"$match": {}}]


class IndexedCatalog(Document):
    code: Annotated[str, Indexed(unique=True)]


class OptionalDetailPart(BaseModel):
    maybe_count: int | None
    number: int = 1


class CompactNestedRecord(Document):
    detail: OptionalDetailPart

    class Settings:
        keep_nulls = False


class TenantAccount(Document):
    name: str


class UnmanagedTenantAccount(Document):
    name: str

    class Settings:
        manage_schema = False


async def _collection_options(
    database: AsyncDatabase[Any], name: str
) -> dict[str, Any] | None:
    found = [
        entry
        async for entry in await database.list_collections(
            filter={"name": name}
        )
    ]
    return found[0].get("options", {}) if found else None


async def test_default_manage_schema_is_off_and_leaves_no_validator() -> None:
    async with init(Member) as env:
        options = await _collection_options(
            env.database, Member.beanie_model.collection_name
        )
        assert not options or "validator" not in options


async def test_manage_schema_true_creates_collection_with_validator() -> None:
    async with init(Member, manage_schema=True) as env:
        options = await _collection_options(
            env.database, Member.beanie_model.collection_name
        )
        assert options is not None
        assert options["validationLevel"] == "moderate"
        assert options["validationAction"] == "error"
        schema = options["validator"]["$jsonSchema"]
        assert schema["required"] == ["name"]
        assert schema["properties"]["age"] == {"bsonType": ["int", "long"]}


async def test_validator_refuses_invalid_raw_rows_and_accepts_valid() -> None:
    async with init(Member, manage_schema=True) as env:
        await Member(name="ok", age=3).insert()
        collection = env.database[Member.beanie_model.collection_name]
        with pytest.raises(WriteError) as wrong_type:
            await collection.insert_one({"name": 5})
        assert wrong_type.value.code == 121
        with pytest.raises(WriteError) as missing_required:
            await collection.insert_one({"age": 1})
        assert missing_required.value.code == 121


async def test_existing_collection_gets_validator_via_collmod() -> None:
    async with scratch_database("schema") as database:
        collection_name = Member.__name__
        await database.create_collection(collection_name)
        await database[collection_name].insert_one({"name": 7})

        await init_on(database, Member, manage_schema=True)

        options = await _collection_options(database, collection_name)
        assert options is not None
        assert options["validationLevel"] == "moderate"
        assert await database[collection_name].count_documents({}) == 1
        with pytest.raises(WriteError) as caught:
            await database[collection_name].insert_one({"name": 8})
        assert caught.value.code == 121


async def test_changed_validator_is_overwritten_at_next_init() -> None:
    async with scratch_database("schema") as database:
        await init_on(database, Member, manage_schema=True)
        collection_name = Member.beanie_model.collection_name
        await database.command(
            {
                "collMod": collection_name,
                "validator": {"$jsonSchema": {"required": ["other"]}},
            }
        )
        await init_on(database, Member, manage_schema=True)
        options = await _collection_options(database, collection_name)
        assert options is not None
        schema = options["validator"]["$jsonSchema"]
        assert schema["required"] == ["name"]


async def test_class_setting_overrides_init_parameter() -> None:
    async with init(OptOutRecord, OptInRecord, manage_schema=True) as env:
        off_options = await _collection_options(
            env.database, OptOutRecord.beanie_model.collection_name
        )
        on_options = await _collection_options(
            env.database, OptInRecord.beanie_model.collection_name
        )
        assert not off_options or "validator" not in off_options
        assert on_options is not None
        assert "validator" in on_options

    async with init(OptOutRecord, OptInRecord, manage_schema=False) as env:
        off_options = await _collection_options(
            env.database, OptOutRecord.beanie_model.collection_name
        )
        on_options = await _collection_options(
            env.database, OptInRecord.beanie_model.collection_name
        )
        assert not off_options or "validator" not in off_options
        assert on_options is not None
        assert "validator" in on_options


async def test_untranslatable_model_is_skipped_without_validator() -> None:
    async with init(TupleRecord, manage_schema=True) as env:
        options = await _collection_options(
            env.database, TupleRecord.beanie_model.collection_name
        )
        assert not options or "validator" not in options


async def test_time_series_and_view_are_skipped_without_validator() -> None:
    async with init(
        Member, MemberView, TelemetryEvent, manage_schema=True
    ) as env:
        member_options = await _collection_options(
            env.database, Member.beanie_model.collection_name
        )
        series_options = await _collection_options(
            env.database, TelemetryEvent.beanie_model.collection_name
        )
        view_options = await _collection_options(
            env.database, MemberView.beanie_model.collection_name
        )
        assert member_options is not None
        assert "validator" in member_options
        assert series_options is not None
        assert "validator" not in series_options
        assert view_options is not None
        assert "validator" not in view_options


async def test_family_classes_share_one_any_of_validator() -> None:
    async with init(Vehicle, CargoTruck, manage_schema=True) as env:
        await Vehicle(model_name="sedan").insert()
        await CargoTruck(model_name="hauler", payload_tons=5).insert()
        options = await _collection_options(
            env.database, Vehicle.beanie_model.collection_name
        )
        assert options is not None
        schema = options["validator"]["$jsonSchema"]
        assert len(schema["anyOf"]) == 2


async def test_root_class_decides_whether_family_collection_is_managed() -> (
    None
):
    async with init(UnmanagedRoot, ManagedChild, manage_schema=True) as env:
        options = await _collection_options(
            env.database, UnmanagedRoot.beanie_model.collection_name
        )
        assert not options or "validator" not in options

    async with init(ManagedRoot, UnmanagedChild, manage_schema=False) as env:
        options = await _collection_options(
            env.database, ManagedRoot.beanie_model.collection_name
        )
        assert options is not None
        assert "validator" in options
        schema = options["validator"]["$jsonSchema"]
        assert len(schema["anyOf"]) == 2


async def test_missing_collmod_privilege_raises_init_error_with_hint() -> None:
    app_name = unique_app_name()
    db_name = unique_database_name("collmod")
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=app_name
    )
    database = client[db_name]
    try:
        await database.create_collection(Member.__name__)
        async with failpoint(
            client,
            data={"failCommands": ["collMod", "create"], "errorCode": 13},
        ):
            with pytest.raises(InitError) as caught:
                await init_on(database, Member, manage_schema=True)
        assert "collMod" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "collMod" in caught.value.beanie_hint
        assert "manage_schema=False" in caught.value.beanie_hint
    finally:
        await client.drop_database(db_name)
        await client.close()


async def test_non_authorization_operation_failure_is_not_wrapped_in_init_error() -> (
    None
):
    app_name = unique_app_name()
    db_name = unique_database_name("collmod_err")
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=app_name
    )
    database = client[db_name]
    try:
        await database.create_collection(Member.__name__)
        async with failpoint(
            client,
            data={"failCommands": ["collMod", "create"], "errorCode": 2},
        ):
            with pytest.raises(OperationFailure) as caught:
                await init_on(database, Member, manage_schema=True)
        assert caught.value.code == 2
    finally:
        await client.drop_database(db_name)
        await client.close()


async def test_fast_start_with_manage_schema_raises_not_supported() -> None:
    with pytest.raises(NotSupportedError) as caught:
        async with init(TupleRecord, manage_schema=True, fast_start=True):
            pass
    message = str(caught.value)
    assert "collection schema" in message
    assert "fast_start" in message
    assert caught.value.beanie_hint is not None
    assert "fast_start" in caught.value.beanie_hint
    assert "manage_schema=False" in caught.value.beanie_hint


async def test_collection_created_by_index_step_still_gets_validator() -> None:
    async with init(IndexedCatalog, manage_schema=True) as env:
        options = await _collection_options(
            env.database, IndexedCatalog.beanie_model.collection_name
        )
        assert options is not None
        assert "validator" in options


async def test_nested_none_inserts_cleanly_under_keep_nulls_false() -> None:
    async with init(CompactNestedRecord, manage_schema=True):
        saved = await CompactNestedRecord(
            detail=OptionalDetailPart(maybe_count=None)
        ).insert()
        raw = await CompactNestedRecord.get_pymongo_collection().find_one(
            {"_id": saved.id}
        )
        assert raw == {"_id": saved.id, "detail": {"number": 1}}


# -- extra databases and add_database -----------------------------------------


async def test_extra_databases_in_init_receive_validator_when_enabled() -> (
    None
):
    async with (
        scratch_database("main") as main_db,
        scratch_database("extra_a") as extra_a,
        scratch_database("extra_b") as extra_b,
    ):
        await init_on(
            main_db,
            TenantAccount,
            databases=[extra_a, extra_b],
            manage_schema=True,
        )
        collection_name = TenantAccount.beanie_model.collection_name
        for database in (main_db, extra_a, extra_b):
            options = await _collection_options(database, collection_name)
            assert options is not None
            assert "validator" in options


async def test_extra_databases_in_init_get_no_validator_by_default() -> None:
    async with (
        scratch_database("main") as main_db,
        scratch_database("extra_a") as extra_a,
        scratch_database("extra_b") as extra_b,
    ):
        await init_on(main_db, TenantAccount, databases=[extra_a, extra_b])
        collection_name = TenantAccount.beanie_model.collection_name
        for database in (main_db, extra_a, extra_b):
            options = await _collection_options(database, collection_name)
            assert not options or "validator" not in options


async def test_add_database_has_its_own_manage_schema_flag() -> None:
    async with (
        scratch_database("main") as main_db,
        scratch_database("extra_off") as extra_off,
        scratch_database("extra_on") as extra_on,
    ):
        await init_on(main_db, TenantAccount)
        await add_database(extra_off, document_models=[TenantAccount])
        await add_database(
            extra_on, document_models=[TenantAccount], manage_schema=True
        )
        collection_name = TenantAccount.beanie_model.collection_name
        main_options = await _collection_options(main_db, collection_name)
        off_options = await _collection_options(extra_off, collection_name)
        on_options = await _collection_options(extra_on, collection_name)
        assert not main_options or "validator" not in main_options
        assert not off_options or "validator" not in off_options
        assert on_options is not None
        assert "validator" in on_options


async def test_class_setting_beats_add_database_manage_schema_flag() -> None:
    async with (
        scratch_database("main") as main_db,
        scratch_database("extra") as extra_db,
    ):
        await init_on(main_db, UnmanagedTenantAccount)
        await add_database(
            extra_db,
            document_models=[UnmanagedTenantAccount],
            manage_schema=True,
        )
        options = await _collection_options(
            extra_db, UnmanagedTenantAccount.beanie_model.collection_name
        )
        assert not options or "validator" not in options

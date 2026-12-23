"""Contract tests for docs/odm/collection-schema.md: public promises, defaults,
validation level and action, skipped collections, error classes with hints,
family root precedence, extra databases, and server enforcement."""

from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import WriteError

from beanie import Document, View
from beanie.database import add_database
from beanie.exceptions import InitError, NotSupportedError
from beanie.settings import TimeSeriesConfig
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.contract


class Customer(Document):
    name: str
    age: int = 0


class OptOutCustomer(Document):
    name: str

    class Settings:
        manage_schema = False


class OptInCustomer(Document):
    name: str

    class Settings:
        manage_schema = True


class UnmanagedFamilyRoot(Document):
    title: str

    class Settings:
        is_root = True
        manage_schema = False


class ManagedFamilyChild(UnmanagedFamilyRoot):
    score: int = 0

    class Settings:
        manage_schema = True


class CustomerView(View):
    name: str

    class Settings:
        source = Customer
        pipeline = [{"$match": {}}]


class MetricSeries(Document):
    value: int = 0

    class Settings:
        timeseries = TimeSeriesConfig(time_field="recorded_at")


class TupleHolder(Document):
    pair: tuple[int, str] = (1, "a")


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


async def test_manage_schema_defaults_to_off_and_leaves_no_validator() -> None:
    async with init(Customer) as env:
        options = await _collection_options(
            env.database, Customer.beanie_model.collection_name
        )
        assert not options or "validator" not in options


async def test_manage_schema_true_sets_moderate_level_and_error_action() -> (
    None
):
    async with init(Customer, manage_schema=True) as env:
        options = await _collection_options(
            env.database, Customer.beanie_model.collection_name
        )
        assert options is not None
        assert options["validationLevel"] == "moderate"
        assert options["validationAction"] == "error"
        json_schema = options["validator"]["$jsonSchema"]
        assert json_schema["bsonType"] == "object"
        assert json_schema["required"] == ["name"]
        assert "_id" not in json_schema.get("required", [])


async def test_settings_manage_schema_overrides_init_argument() -> None:
    async with init(OptOutCustomer, OptInCustomer, manage_schema=True) as env:
        out_options = await _collection_options(
            env.database, OptOutCustomer.beanie_model.collection_name
        )
        in_options = await _collection_options(
            env.database, OptInCustomer.beanie_model.collection_name
        )
        assert not out_options or "validator" not in out_options
        assert in_options is not None
        assert "validator" in in_options

    async with init(OptOutCustomer, OptInCustomer, manage_schema=False) as env:
        out_options = await _collection_options(
            env.database, OptOutCustomer.beanie_model.collection_name
        )
        in_options = await _collection_options(
            env.database, OptInCustomer.beanie_model.collection_name
        )
        assert not out_options or "validator" not in out_options
        assert in_options is not None
        assert "validator" in in_options


async def test_root_class_decides_whether_family_collection_is_managed() -> (
    None
):
    async with init(
        UnmanagedFamilyRoot, ManagedFamilyChild, manage_schema=True
    ) as env:
        options = await _collection_options(
            env.database, UnmanagedFamilyRoot.beanie_model.collection_name
        )
        assert not options or "validator" not in options


async def test_views_time_series_and_untranslatable_types_get_no_validator() -> (
    None
):
    async with init(
        Customer, CustomerView, MetricSeries, TupleHolder, manage_schema=True
    ) as env:
        customer_opts = await _collection_options(
            env.database, Customer.beanie_model.collection_name
        )
        view_opts = await _collection_options(
            env.database, CustomerView.beanie_model.collection_name
        )
        series_opts = await _collection_options(
            env.database, MetricSeries.beanie_model.collection_name
        )
        tuple_opts = await _collection_options(
            env.database, TupleHolder.beanie_model.collection_name
        )
        assert customer_opts is not None
        assert "validator" in customer_opts
        assert not view_opts or "validator" not in view_opts
        assert not series_opts or "validator" not in series_opts
        assert not tuple_opts or "validator" not in tuple_opts


async def test_missing_collmod_privilege_raises_init_error_with_hint() -> None:
    app_name = unique_app_name()
    db_name = unique_database_name("contract_collmod")
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=app_name
    )
    database = client[db_name]
    try:
        await database.create_collection(Customer.__name__)
        async with failpoint(
            client,
            data={"failCommands": ["collMod", "create"], "errorCode": 13},
        ):
            with pytest.raises(InitError) as caught:
                await init_on(database, Customer, manage_schema=True)
        assert "collMod" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "collMod" in caught.value.beanie_hint
        assert "manage_schema=False" in caught.value.beanie_hint
    finally:
        await client.drop_database(db_name)
        await client.close()


async def test_fast_start_with_manage_schema_raises_not_supported_error_with_hint() -> (
    None
):
    with pytest.raises(NotSupportedError) as caught:
        async with init(Customer, manage_schema=True, fast_start=True):
            pass
    message = str(caught.value)
    assert "collection schema" in message
    assert "fast_start" in message
    assert caught.value.beanie_hint is not None
    assert "fast_start" in caught.value.beanie_hint
    assert "manage_schema=False" in caught.value.beanie_hint


async def test_extra_databases_follow_init_flag_and_add_database_defaults_to_off() -> (
    None
):
    async with (
        scratch_database("contract_main") as main_db,
        scratch_database("contract_init_extra") as init_extra,
        scratch_database("contract_added_default") as added_default,
        scratch_database("contract_added_on") as added_on,
    ):
        await init_on(
            main_db, Customer, databases=[init_extra], manage_schema=True
        )
        await add_database(added_default, document_models=[Customer])
        await add_database(
            added_on, document_models=[Customer], manage_schema=True
        )
        collection_name = Customer.beanie_model.collection_name
        main_opts = await _collection_options(main_db, collection_name)
        init_extra_opts = await _collection_options(
            init_extra, collection_name
        )
        added_default_opts = await _collection_options(
            added_default, collection_name
        )
        added_on_opts = await _collection_options(added_on, collection_name)
        assert main_opts is not None
        assert "validator" in main_opts
        assert init_extra_opts is not None
        assert "validator" in init_extra_opts
        assert not added_default_opts or "validator" not in added_default_opts
        assert added_on_opts is not None
        assert "validator" in added_on_opts


async def test_validator_rejects_wrong_bson_type_with_121_and_allows_extra_keys() -> (
    None
):
    async with init(Customer, manage_schema=True):
        collection = Customer.get_pymongo_collection()
        with pytest.raises(WriteError) as caught:
            await collection.insert_one({"name": "Ada", "age": "wrong"})
        assert caught.value.code == 121

        inserted = await collection.insert_one(
            {"name": "Ada", "age": 30, "extra_key": "allowed"}
        )
        assert inserted.inserted_id is not None

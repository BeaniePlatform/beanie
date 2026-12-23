"""Named databases in `init_beanie(databases=Mapping | Sequence)` and cleanup
on `InitResult.close()` or failed initialization."""

from typing import Annotated, Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie import Database, Document, init_beanie
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    DatabaseMismatchError,
    InitError,
)
from beanie.fields import Indexed
from tests.support.database import (
    dsn_with_database,
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Shipment(Document):
    code: Annotated[str, Indexed(unique=True)]


class Warehouse(Document):
    city: str


async def test_init_beanie_mapping_prepares_indexes_and_close_cleans_up():
    async with scratch_database("init_named_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("init_named_eu")]
        us_db = client[unique_database_name("init_named_us")]
        try:
            result = await init_beanie(
                database=main_db,
                databases={"eu": eu_db, "us": us_db},
                document_models=[Shipment, Warehouse],
            )
            try:
                assert Shipment.beanie_model.database("eu") == Database(eu_db)
                assert Shipment.beanie_model.database("us") == Database(us_db)
                assert Warehouse.beanie_model.database("eu") == Database(eu_db)
                assert set(Shipment.beanie_model.databases) == {
                    main_db.name,
                    "eu",
                    "us",
                }

                # Extra databases are prepared with indexes, not merely stored in a dict.
                with Shipment.beanie_model.database("eu"):
                    await Shipment(code="EU-001").insert()
                    with pytest.raises(DuplicateKeyError):
                        await Shipment(code="EU-001").insert()

                with Shipment.beanie_model.database("us"):
                    await Shipment(code="US-001").insert()
                    assert [
                        item.code
                        for item in await Shipment.find_all().to_list()
                    ] == ["US-001"]
            finally:
                await result.close()

            # Closing InitResult uninitializes both models and clears named databases.
            for model in (Shipment, Warehouse):
                with pytest.raises(CollectionNotInitializedError) as uninit:
                    model.beanie_model.database()
                assert model.__name__ in str(uninit.value)
                assert "init_beanie" in uninit.value.beanie_hint

            seq_result = await init_beanie(
                database=main_db,
                databases=[eu_db],
                document_models=[Shipment],
            )
            try:
                assert Shipment.beanie_model.database(eu_db.name) == Database(
                    eu_db
                )
                with pytest.raises(DatabaseMismatchError) as old_name:
                    Shipment.beanie_model.database("eu")
                assert "Shipment" in str(old_name.value)
                assert "eu" in str(old_name.value)
                assert "add_database" in old_name.value.beanie_hint
            finally:
                await seq_result.close()
        finally:
            await client.drop_database(eu_db.name)
            await client.drop_database(us_db.name)


async def test_failed_init_beanie_rolls_back_named_databases():
    async with scratch_database("init_rb_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("init_rb_eu")]
        closed_client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
        closed_db = closed_client[unique_database_name("init_rb_closed")]
        await closed_client.close()
        try:
            initial = await init_beanie(
                database=main_db,
                databases={"eu": eu_db},
                document_models=[Shipment],
            )
            try:
                with pytest.raises((BeanieError, PyMongoError)):
                    await init_beanie(
                        database=main_db,
                        databases={"broken": closed_db},
                        document_models=[Shipment],
                    )
                assert Shipment.beanie_model.database("eu") == Database(eu_db)
                assert "broken" not in Shipment.beanie_model.databases
            finally:
                await initial.close()
        finally:
            await client.drop_database(eu_db.name)


async def test_init_beanie_mapping_alias_to_main_database_is_registered():
    async with scratch_database("init_alias_main") as main_db:
        result = await init_beanie(
            database=main_db,
            databases={"primary": main_db},
            document_models=[Shipment],
        )
        try:
            assert Shipment.beanie_model.database("primary") == Database(
                main_db
            )
            assert "primary" in Shipment.beanie_model.databases
        finally:
            await result.close()


async def test_init_beanie_rejects_invalid_databases_mapping_entries():
    async with scratch_database("init_bad_map") as main_db:
        client = main_db.client
        other_db = client[unique_database_name("init_bad_other")]
        try:
            for bad_key_value in ("", "   "):
                with pytest.raises(InitError) as bad_key:
                    await init_beanie(
                        database=main_db,
                        databases={bad_key_value: main_db},
                        document_models=[Shipment],
                    )
                assert "name" in str(bad_key.value)
                assert "non-empty" in bad_key.value.beanie_hint

            bad_mapping: Any = {"eu": "not-a-db"}
            with pytest.raises(InitError) as bad_val:
                await init_beanie(
                    database=main_db,
                    databases=bad_mapping,
                    document_models=[Shipment],
                )
            assert "AsyncDatabase" in str(bad_val.value)
            assert "AsyncDatabase" in bad_val.value.beanie_hint

            bad_sequence: Any = ["not-a-db"]
            with pytest.raises(InitError) as bad_seq:
                await init_beanie(
                    database=main_db,
                    databases=bad_sequence,
                    document_models=[Shipment],
                )
            assert "AsyncDatabase" in str(bad_seq.value)
            assert "AsyncDatabase" in bad_seq.value.beanie_hint

            # Mapping main_db.name to a DIFFERENT database collides with the main database.
            with pytest.raises(InitError) as collision:
                await init_beanie(
                    database=main_db,
                    databases={main_db.name: other_db},
                    document_models=[Shipment],
                )
            assert main_db.name in str(collision.value)
            assert "different" in collision.value.beanie_hint.lower()
        finally:
            await client.drop_database(other_db.name)


async def test_init_beanie_connection_strings_register_named_databases():
    async with scratch_database("init_cs_main") as main_db:
        extra_name = unique_database_name("init_cs_extra")
        result = await init_beanie(
            database=main_db,
            connection_strings=[dsn_with_database(extra_name)],
            document_models=[Shipment],
        )
        try:
            assert extra_name in Shipment.beanie_model.databases
            assert (
                Shipment.beanie_model.database(extra_name).name == extra_name
            )
        finally:
            await result.close()
            await main_db.client.drop_database(extra_name)

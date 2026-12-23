"""First-class `Database` handle, `Model.beanie_model.database(...)`,
`Model.beanie_model.databases`, named `add_database(..., name=...)`,
cross-model equality and shared context blocks, and async database commands."""

import asyncio
from collections.abc import Mapping
from typing import Annotated, Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError

import beanie
import beanie.database
from beanie import Database, Document, View
from beanie.database import Database as DatabaseFromModule
from beanie.database import Privileges, ServerInfo, add_database
from beanie.exceptions import (
    AccessError,
    BeanieError,
    CollectionNotInitializedError,
    DatabaseMismatchError,
    ExternalError,
    InitError,
    UsageError,
)
from beanie.fields import Indexed
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Order(Document):
    reference: Annotated[str, Indexed(unique=True)]
    total: int = 0


class OrderSummaryView(View):
    reference: str
    total: int

    class Settings:
        source = Order
        pipeline = [{"$project": {"reference": 1, "total": 1}}]


class Invoice(Document):
    number: str
    amount: int = 0


class UninitializedRecord(Document):
    label: str


def test_database_export_and_removed_use_database_surface():
    assert Database is DatabaseFromModule
    assert "Database" in beanie.__all__
    assert "Database" in beanie.database.__all__
    assert "use_database" not in beanie.database.__all__
    assert "database" not in beanie.__all__
    assert not callable(beanie.database)

    def _import_use_database() -> object:
        from beanie.database import use_database

        return use_database

    with pytest.raises(ImportError):
        _import_use_database()


async def test_database_properties_repr_and_invalid_argument():
    async with scratch_database("handle_props") as raw_db:
        handle = Database(raw_db)
        assert handle.name == raw_db.name
        assert handle.raw is raw_db
        assert raw_db.name in repr(handle)

    bad_arg: Any = None
    with pytest.raises(InitError) as caught:
        Database(bad_arg)
    assert "AsyncDatabase" in str(caught.value)
    assert "NoneType" in str(caught.value)
    assert "AsyncDatabase" in caught.value.beanie_hint


async def test_database_equality_and_hash_by_client_and_name():
    async with scratch_database("handle_eq") as first_db:
        client = first_db.client
        same_ref = client[first_db.name]
        other_db = client[unique_database_name("handle_other")]
        other_client: AsyncMongoClient[Any] = AsyncMongoClient(
            server_dsn(),
            replicaset="other_rs_for_equality",
            connect=False,
        )
        try:
            same_name_other_client_db = other_client[first_db.name]
            assert other_client != client

            handle_one = Database(first_db)
            handle_same = Database(same_ref)
            handle_other_name = Database(other_db)
            handle_other_client = Database(same_name_other_client_db)

            assert handle_one == handle_same
            assert hash(handle_one) == hash(handle_same)
            assert len({handle_one, handle_same}) == 1
            assert handle_one != handle_other_name
            assert handle_one != handle_other_client
            assert handle_one != first_db.name
            assert handle_one != first_db
        finally:
            await other_client.close()


async def test_database_context_manager_sync_async_nesting_and_unwinding():
    async with scratch_database("ctx_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("ctx_eu")]
        us_db = client[unique_database_name("ctx_us")]
        try:
            await init_on(main_db, Order, databases={"eu": eu_db, "us": us_db})
            eu_handle = Order.beanie_model.database("eu")
            us_handle = Order.beanie_model.database("us")

            with eu_handle as entered:
                assert entered is eu_handle
                assert Order.beanie_model.database() == eu_handle
                await Order(reference="EU-1", total=10).insert()
                with us_handle as inner:
                    assert inner is us_handle
                    assert Order.beanie_model.database() == us_handle
                    # Explicit named lookup returns the named DB even inside another block.
                    assert Order.beanie_model.database("eu") == eu_handle
                    await Order(reference="US-1", total=20).insert()
                assert Order.beanie_model.database() == eu_handle

            assert Order.beanie_model.database().raw == main_db

            # Exception unwinding restores outer block and then default database (sync + async).
            def _raise_inner_sync() -> None:
                with us_handle:
                    assert Order.beanie_model.database() == us_handle
                    raise RuntimeError("inner-sync")

            def _raise_outer_sync() -> None:
                with eu_handle:
                    assert Order.beanie_model.database() == eu_handle
                    with pytest.raises(RuntimeError, match="inner-sync"):
                        _raise_inner_sync()
                    assert Order.beanie_model.database() == eu_handle
                    raise RuntimeError("boom-sync")

            async def _raise_outer_async() -> None:
                async with eu_handle:
                    assert Order.beanie_model.database() == eu_handle
                    raise RuntimeError("boom-async")

            with pytest.raises(RuntimeError, match="boom-sync"):
                _raise_outer_sync()
            assert Order.beanie_model.database().raw == main_db

            with pytest.raises(RuntimeError, match="boom-async"):
                await _raise_outer_async()
            assert Order.beanie_model.database().raw == main_db

            async with eu_handle as async_entered:
                assert async_entered is eu_handle
                eu_orders = await Order.find_all().to_list()
                assert [order.reference for order in eu_orders] == ["EU-1"]

            async with us_handle:
                us_orders = await Order.find_all().to_list()
                assert [order.reference for order in us_orders] == ["US-1"]

            assert await Order.find_all().to_list() == []
        finally:
            await client.drop_database(eu_db.name)
            await client.drop_database(us_db.name)


async def test_database_context_manager_task_isolation_and_bad_exit():
    async with scratch_database("ctx_iso_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("ctx_iso_eu")]
        us_db = client[unique_database_name("ctx_iso_us")]
        try:
            await init_on(main_db, Order, databases={"eu": eu_db, "us": us_db})
            eu_handle = Order.beanie_model.database("eu")
            us_handle = Order.beanie_model.database("us")

            # Two concurrent tasks using DIFFERENT handles stay isolated.
            both_entered = asyncio.Barrier(2)
            seen_per_task: dict[str, str] = {}

            async def run_in_region(
                label: str, handle: Database, ref: str
            ) -> None:
                async with handle:
                    await both_entered.wait()
                    seen_per_task[label] = Order.beanie_model.database().name
                    await Order(reference=ref, total=1).insert()
                    await asyncio.sleep(0.01)
                    assert Order.beanie_model.database() == handle
                assert Order.beanie_model.database().raw == main_db

            await asyncio.gather(
                run_in_region("eu", eu_handle, "ISO-EU"),
                run_in_region("us", us_handle, "ISO-US"),
            )
            assert seen_per_task == {"eu": eu_db.name, "us": us_db.name}
            assert Order.beanie_model.database().raw == main_db

            async with eu_handle:
                assert [
                    o.reference for o in await Order.find_all().to_list()
                ] == ["ISO-EU"]
            async with us_handle:
                assert [
                    o.reference for o in await Order.find_all().to_list()
                ] == ["ISO-US"]

            # Two concurrent tasks sharing the SAME handle instance each reset their own token.
            same_barrier = asyncio.Barrier(2)
            shared_after: list[str] = []

            async def share_handle() -> None:
                async with eu_handle:
                    await same_barrier.wait()
                    assert Order.beanie_model.database() == eu_handle
                    await asyncio.sleep(0.01)
                shared_after.append(Order.beanie_model.database().name)

            await asyncio.gather(share_handle(), share_handle())
            assert shared_after == [main_db.name, main_db.name]

            with pytest.raises(UsageError) as not_entered:
                eu_handle.__exit__(None, None, None)
            assert "was not entered" in str(not_entered.value)
            assert "same task" in not_entered.value.beanie_hint

            entered_event = asyncio.Event()

            async def enter_only() -> None:
                eu_handle.__enter__()
                entered_event.set()
                await asyncio.sleep(0)

            task = asyncio.create_task(enter_only())
            await entered_event.wait()
            await task
            with pytest.raises(UsageError) as cross_task:
                eu_handle.__exit__(None, None, None)
            assert "another context" in str(cross_task.value)
            assert "same task" in cross_task.value.beanie_hint
        finally:
            await client.drop_database(eu_db.name)
            await client.drop_database(us_db.name)


async def test_unprepared_database_block_refuses_model_queries():
    async with scratch_database("unprep_main") as main_db:
        client = main_db.client
        unprepared_db = client[unique_database_name("unprep_other")]
        try:
            await init_on(main_db, Order)
            with (
                Database(unprepared_db),
                pytest.raises(DatabaseMismatchError) as caught,
            ):
                await Order.find_all().to_list()
            assert "Order" in str(caught.value)
            assert unprepared_db.name in str(caught.value)
            assert "add_database" in caught.value.beanie_hint
        finally:
            await client.drop_database(unprepared_db.name)


async def test_cross_model_equality_and_shared_context_block():
    async with scratch_database("shared_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("shared_eu")]
        try:
            await init_on(main_db, Order, Invoice, databases={"eu": eu_db})
            order_eu = Order.beanie_model.database("eu")
            invoice_eu = Invoice.beanie_model.database("eu")

            assert order_eu == invoice_eu
            assert hash(order_eu) == hash(invoice_eu)
            assert order_eu.raw == eu_db

            with order_eu:
                await Order(reference="ORD-EU", total=50).insert()
                await Invoice(number="INV-EU", amount=50).insert()

            assert await Order.find_all().to_list() == []
            assert await Invoice.find_all().to_list() == []

            with invoice_eu:
                orders = await Order.find_all().to_list()
                invoices = await Invoice.find_all().to_list()
                assert [order.reference for order in orders] == ["ORD-EU"]
                assert [inv.number for inv in invoices] == ["INV-EU"]
        finally:
            await client.drop_database(eu_db.name)


async def test_model_beanie_model_databases_mapping_and_errors():
    with pytest.raises(CollectionNotInitializedError) as uninit_db:
        UninitializedRecord.beanie_model.database()
    assert "UninitializedRecord" in str(uninit_db.value)
    assert "not set up" in str(uninit_db.value)
    assert "init_beanie" in uninit_db.value.beanie_hint

    with pytest.raises(CollectionNotInitializedError) as uninit_map:
        _ = UninitializedRecord.beanie_model.databases
    assert "UninitializedRecord" in str(uninit_map.value)
    assert "not set up" in str(uninit_map.value)
    assert "init_beanie" in uninit_map.value.beanie_hint

    async with scratch_database("map_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("map_eu")]
        us_db = client[unique_database_name("map_us")]
        try:
            await init_on(main_db, Order, databases={"eu": eu_db})
            us_handle = await add_database(
                us_db, name="us", document_models=[Order]
            )
            assert isinstance(us_handle, Database)
            assert us_handle.raw == us_db
            assert Order.beanie_model.database("us") == us_handle

            # Verify add_database actually prepared indexes on us_db.
            with us_handle:
                await Order(reference="DUP-US", total=1).insert()
                with pytest.raises(DuplicateKeyError):
                    await Order(reference="DUP-US", total=2).insert()

            all_dbs = Order.beanie_model.databases
            assert isinstance(all_dbs, Mapping)
            assert main_db.name in all_dbs
            assert all_dbs["eu"] == Database(eu_db)
            assert all_dbs["us"] == Database(us_db)

            mutable_view: Any = all_dbs
            with pytest.raises(TypeError):
                mutable_view["other"] = Database(eu_db)

            with pytest.raises(DatabaseMismatchError) as missing:
                Order.beanie_model.database("missing")
            assert "Order" in str(missing.value)
            assert "missing" in str(missing.value)
            assert "add_database" in missing.value.beanie_hint

            for bad_name in ("", "   "):
                with pytest.raises(InitError) as bad_alias:
                    await add_database(
                        us_db, name=bad_name, document_models=[Order]
                    )
                assert "name" in str(bad_alias.value)
                assert "non-empty" in bad_alias.value.beanie_hint
        finally:
            await client.drop_database(eu_db.name)
            await client.drop_database(us_db.name)


async def test_add_database_without_name_defaults_to_database_name():
    async with scratch_database("add_default_main") as main_db:
        client = main_db.client
        tenant_db = client[unique_database_name("add_default_tenant")]
        try:
            await init_on(main_db, Order)
            handle = await add_database(tenant_db, document_models=[Order])
            assert isinstance(handle, Database)
            assert handle.name == tenant_db.name
            assert handle.raw == tenant_db
            assert Order.beanie_model.database(tenant_db.name) == handle
            assert tenant_db.name in Order.beanie_model.databases
        finally:
            await client.drop_database(tenant_db.name)


async def test_database_commands_ping_server_info_collections_privileges():
    async with init(Order, OrderSummaryView) as test_db:
        raw_db = test_db.database
        handle = Order.beanie_model.database()
        assert handle.raw == raw_db

        assert await handle.ping() is True

        await Order(reference="CMD-1", total=1).insert()

        raw_build_info = await raw_db.command({"buildInfo": 1})
        expected_version = str(raw_build_info["version"])
        info = await handle.server_info()
        assert isinstance(info, ServerInfo)
        assert info.version == expected_version
        assert info.database_major_version == int(
            expected_version.split(".")[0]
        )
        assert Order.beanie_model.collection_name in info.existing_collections

        names = await handle.collections()
        assert Order.beanie_model.collection_name in names
        assert "system.views" not in names
        assert not any(name.startswith("system.") for name in names)

        names_with_system = await handle.collections(include_system=True)
        assert Order.beanie_model.collection_name in names_with_system
        assert "system.views" in names_with_system

        privs = await handle.privileges()
        assert isinstance(privs, Privileges)
        assert privs.failed is False
        assert isinstance(privs.restricted, bool)
        assert isinstance(privs.resources, tuple)


async def test_database_commands_wrap_driver_errors_with_hint():
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    raw_db = client[unique_database_name("closed_cmd")]
    handle = Database(raw_db)
    await client.close()

    with pytest.raises(ExternalError) as ping_err:
        await handle.ping()
    assert "ping" in str(ping_err.value)
    assert "connection" in ping_err.value.beanie_hint
    assert ping_err.value.__cause__ is not None

    with pytest.raises(ExternalError) as info_err:
        await handle.server_info()
    assert "server" in str(info_err.value).lower()
    assert "connection" in info_err.value.beanie_hint
    assert info_err.value.__cause__ is not None

    with pytest.raises(ExternalError) as coll_err:
        await handle.collections()
    assert "collection" in str(coll_err.value).lower()
    assert "connection" in coll_err.value.beanie_hint
    assert coll_err.value.__cause__ is not None

    with pytest.raises(AccessError) as priv_err:
        await handle.privileges()
    assert isinstance(priv_err.value, BeanieError)
    assert "privileges" in str(priv_err.value)
    assert "connectionStatus" in priv_err.value.beanie_hint
    assert priv_err.value.__cause__ is not None

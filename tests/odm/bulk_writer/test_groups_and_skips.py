"""Multi-collection queueing, batch grouping, ordering, driver options,
concurrency, validation bypass, and error wrapping on `BulkWriter`."""

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest
from pymongo import (
    AsyncMongoClient,
    DeleteOne,
    InsertOne,
    UpdateOne,
)
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import BulkWriteError, OperationFailure

from beanie import Document
from beanie._odm.bulk import _with_namespace
from beanie.bulk import BulkWriter, WriterResult
from beanie.database import Database, add_database
from beanie.exceptions import (
    BeanieError,
    DatabaseMismatchError,
    ExternalError,
)
from tests.support.bulk_writer import (
    WriteCommandLog,
    assert_empty_result,
    configure_send_way,
)
from tests.support.database import (
    init,
    init_on,
    require_server_version,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class Customer(Document):
    name: str


class Order(Document):
    total: int = 0


class Item(Document):
    sku: str = ""


class Vehicle(Document):
    wheels: int = 0

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int = 4


class Product(Document):
    name: str = ""
    code: int = 0


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_operations_of_several_collections_share_one_writer(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as database:
        await configure_send_way(database.client, way, Customer, Order, Item)
        writer = BulkWriter()
        await Customer.insert_one(Customer(name="ann"), bulk_writer=writer)
        await Order.insert_one(Order(total=5), bulk_writer=writer)
        await Item.insert_one(Item(sku="a"), bulk_writer=writer)
        assert await Customer.count() == 0
        await writer.commit()
        assert await Customer.count() == 1
        assert await Order.count() == 1
        assert await Item.count() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_one_request_on_client_path_and_one_per_collection_on_queue_path(
    way: str,
) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_req", listeners=[log]) as database:
        await init_on(database, Customer, Order, Item)
        await configure_send_way(database.client, way, Customer, Order, Item)
        log.clear()
        async with BulkWriter() as writer:
            await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
            await Order.insert_one(Order(total=1), bulk_writer=writer)
            await Item.insert_one(Item(sku="s"), bulk_writer=writer)
        if way == "client_bulk_write":
            assert [c for c, _ in log.commands] == ["bulkWrite"]
        else:
            assert [c for c, _ in log.commands] == ["insert"] * 3


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_operations_are_sent_in_call_order(way: str) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_ord", listeners=[log]) as database:
        await init_on(database, Customer, Order, Item)
        await configure_send_way(database.client, way, Customer, Order, Item)
        log.clear()
        writer = BulkWriter()
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=2), bulk_writer=writer)
        await Item.insert_one(Item(sku="s"), bulk_writer=writer)
        await Customer.insert_one(Customer(name="b"), bulk_writer=writer)
        await writer.commit()
        orders = Order.beanie_model.collection_name
        customers = Customer.beanie_model.collection_name
        items = Item.beanie_model.collection_name
        if way == "client_bulk_write":
            (listed,) = log.collection_names()
            assert listed == [orders, customers, items]
            ops = log.named("bulkWrite")[0]["ops"]
            assert [op["insert"] for op in ops] == [0, 1, 0, 2, 1]
        else:
            assert log.collection_names() == [
                [orders],
                [customers],
                [orders],
                [items],
                [customers],
            ]
            assert [len(c["documents"]) for c in log.named("insert")] == [
                1
            ] * 5


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_consecutive_operations_of_one_collection_are_one_batch(
    way: str,
) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_batch", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()
        writer = BulkWriter()
        for number in range(3):
            await Customer.insert_one(
                Customer(name=str(number)), bulk_writer=writer
            )
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await writer.commit()
        if way == "queues":
            assert log.collection_names() == [
                [Customer.beanie_model.collection_name],
                [Order.beanie_model.collection_name],
            ]
            assert len(log.named("insert")[0]["documents"]) == 3
        else:
            assert [c for c, _ in log.commands] == ["bulkWrite"]
            assert len(log.named("bulkWrite")[0]["ops"]) == 4


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_alternating_collections_give_same_effects_on_both_ways(
    way: str,
) -> None:
    async with init(Customer, Order) as database:
        await configure_send_way(database.client, way, Customer, Order)
        writer = BulkWriter()
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "x"}))
        writer._add_operation(Order, InsertOne({"_id": 1, "total": 1}))
        writer._add_operation(Customer, DeleteOne({"_id": 1}))
        writer._add_operation(Order, DeleteOne({"_id": 1}))
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "y"}))
        await writer.commit()
        rows = await Customer.get_pymongo_collection().find().to_list()
        assert [row["name"] for row in rows] == ["y"]
        assert await Order.count() == 0


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_subclass_of_same_collection_is_same_group(way: str) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_sub", listeners=[log]) as database:
        await init_on(database, Vehicle, Car, Order)
        await configure_send_way(database.client, way, Vehicle, Car, Order)
        log.clear()
        writer = BulkWriter()
        await Vehicle.insert_one(Vehicle(wheels=2), bulk_writer=writer)
        await Car.insert_one(Car(wheels=4), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await writer.commit()
        assert await Vehicle.get_pymongo_collection().count_documents({}) == 2
        if way == "queues":
            assert log.collection_names() == [
                [Vehicle.beanie_model.collection_name],
                [Order.beanie_model.collection_name],
            ]
            assert len(log.named("insert")[0]["documents"]) == 2
        else:
            assert [c for c, _ in log.commands] == ["bulkWrite"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_empty_writer_sends_nothing_and_returns_empty_result(
    way: str,
) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_empty", listeners=[log]) as database:
        await init_on(database, Customer)
        await configure_send_way(database.client, way, Customer)
        log.clear()
        writer = BulkWriter()
        assert_empty_result(await writer.commit())
        assert log.commands == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_result_counts_all_collections(way: str) -> None:
    async with init(Customer, Order) as database:
        await configure_send_way(database.client, way, Customer, Order)
        writer = BulkWriter()
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Customer.insert_one(Customer(name="b"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        result = await writer.commit()
        assert result is not None
        assert result.inserted_count == 3
        assert result.acknowledged is True


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_second_commit_after_success_sends_nothing(way: str) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_twice", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()
        writer = BulkWriter()
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await writer.commit()
        sent = len(log.commands)
        assert writer.operations == []
        assert_empty_result(await writer.commit())
        assert len(log.commands) == sent
        assert await Customer.count() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_nothing_is_sent_before_commit(way: str) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_wait", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()
        writer = BulkWriter()
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        assert log.commands == []
        assert len(writer.operations) == 2


async def test_add_operation_returns_none() -> None:
    async with init(Customer):
        writer = BulkWriter()
        add_op: Any = writer._add_operation
        assert add_op(Customer, InsertOne({"name": "a"})) is None


async def test_explicit_commit_inside_context_does_not_write_twice() -> None:
    async with init(Customer):
        async with BulkWriter() as writer:
            writer._add_operation(Customer, InsertOne({"name": "single"}))
            await writer.commit()
        rows = await Customer.find_all().to_list()
        assert [row.name for row in rows] == ["single"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
@pytest.mark.parametrize("ordered", [True, False])
async def test_ordered_flag_reaches_every_request(
    way: str, ordered: bool
) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_flag", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()
        writer = BulkWriter(ordered=ordered)
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await writer.commit()
        assert log.commands
        assert all(cmd["ordered"] is ordered for _, cmd in log.commands)


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_comment_and_validation_bypass_reach_every_request(
    way: str,
) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_opts", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()
        writer = BulkWriter(
            comment="from-test", bypass_document_validation=True
        )
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await writer.commit()
        assert log.commands
        for _, cmd in log.commands:
            assert cmd["comment"] == "from-test"
            assert cmd["bypassDocumentValidation"] is True


@pytest.mark.parametrize("bypass", [False, True])
async def test_bypass_document_validation_is_enforced_by_server(
    bypass: bool,
) -> None:
    async with init(Product) as env:
        coll_name = Product.beanie_model.collection_name
        assert coll_name is not None
        await env.database[coll_name].drop()
        await env.database.create_collection(
            coll_name,
            validator={"$jsonSchema": {"required": ["must_have"]}},
        )
        writer = BulkWriter(bypass_document_validation=bypass)
        writer._add_operation(
            Product, InsertOne({"name": "invalid", "code": 1})
        )
        if bypass:
            await writer.commit()
            assert await env.database[coll_name].count_documents({}) == 1
        else:
            with pytest.raises(BulkWriteError) as caught:
                await writer.commit()
            text = str(caught.value)
            assert "Applied collections: none." in text
            assert f"Not applied: {coll_name}." in text
            assert await env.database[coll_name].count_documents({}) == 0


async def test_query_of_another_database_is_refused_and_not_queued() -> None:
    async with init(Customer, Order) as env:
        other_name = unique_database_name("bw_other_q")
        other = env.client[other_name]
        try:
            await add_database(other, document_models=[Customer, Order])
            async with Database(env.database):
                writer = BulkWriter()
                await Customer.insert_one(
                    Customer(name="a"), bulk_writer=writer
                )
            async with Database(other):
                query = Customer.find(Customer.name == "a")
            with pytest.raises(DatabaseMismatchError) as caught:
                await query.update({"$set": {"name": "b"}}, bulk_writer=writer)
            assert "make one writer for each database" in str(caught.value)
            assert (
                caught.value.beanie_hint
                == "Make one BulkWriter for each database."
            )
            assert len(writer.operations) == 1
        finally:
            await env.client.drop_database(other_name)


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_block_that_raises_sends_nothing(way: str) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_err", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()

        async def block() -> None:
            async with BulkWriter() as writer:
                await Customer.insert_one(
                    Customer(name="a"), bulk_writer=writer
                )
                await Order.insert_one(Order(total=1), bulk_writer=writer)
                raise ZeroDivisionError

        with pytest.raises(ZeroDivisionError):
            await block()
        assert log.commands == []
        assert await Customer.count() == 0


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_block_without_error_commits_at_exit(way: str) -> None:
    async with init(Customer, Order) as database:
        await configure_send_way(database.client, way, Customer, Order)
        async with BulkWriter() as writer:
            await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
            await Order.insert_one(Order(total=1), bulk_writer=writer)
            assert await Customer.count() == 0
        assert await Customer.count() == 1
        assert await Order.count() == 1


async def test_writer_made_for_a_class_takes_that_database() -> None:
    async with init(Customer, Order):
        writer = Customer.bulk_writer()
        assert writer.object_class is Customer
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await writer.commit()
        assert await Customer.count() == 1
        assert await Order.count() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_writer_made_in_use_database_block_writes_to_that_database(
    way: str,
) -> None:
    async with init(Customer, Order) as database:
        await configure_send_way(database.client, way, Customer, Order)
        async with Database(database.database):
            writer = BulkWriter()
            await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
            await Order.insert_one(Order(total=1), bulk_writer=writer)
            await writer.commit()
        assert await Customer.count() == 1
        assert await Order.count() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_operation_with_explicit_namespace_is_sent_as_is(
    way: str,
) -> None:
    async with init(Customer, Order) as database:
        await configure_send_way(database.client, way, Customer, Order)
        writer = BulkWriter()
        namespace = f"{database.name}.{Customer.beanie_model.collection_name}"
        writer._add_operation(
            Customer, InsertOne({"_id": 1, "name": "a"}, namespace=namespace)
        )
        writer._add_operation(Order, InsertOne({"_id": 1, "total": 0}))
        await writer.commit()
        assert await Customer.count() == 1
        assert await Order.count() == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_unacknowledged_write_returns_unacknowledged_result(
    way: str,
) -> None:
    db_name = unique_database_name("bw_quiet")
    quiet: AsyncMongoClient[Any]
    async with AsyncMongoClient(server_dsn(), w=0) as quiet:
        try:
            if way == "client_bulk_write":
                await require_server_version(quiet, (8, 0))
            await init_on(quiet[db_name], Customer, Order)
            if way == "queues":
                await configure_send_way(quiet, "queues", Customer, Order)
            writer = BulkWriter()
            await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
            await Order.insert_one(Order(total=1), bulk_writer=writer)
            result = await writer.commit()
            assert result is not None
            assert result.acknowledged is False
        finally:
            await quiet.drop_database(db_name)


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_updates_and_upserts_are_counted_across_collections(
    way: str,
) -> None:
    async with init(Customer, Order) as database:
        await configure_send_way(database.client, way, Customer, Order)
        await Customer.get_pymongo_collection().insert_one(
            {"_id": 1, "name": "a"}
        )
        writer = BulkWriter()
        writer._add_operation(
            Customer, UpdateOne({"_id": 1}, {"$set": {"name": "b"}})
        )
        writer._add_operation(
            Order, UpdateOne({"_id": 7}, {"$set": {"total": 3}}, upsert=True)
        )
        writer._add_operation(
            Customer,
            UpdateOne({"_id": 2}, {"$set": {"name": "c"}}, upsert=True),
        )
        result = await writer.commit()
        assert result is not None
        assert result.matched_count == 1
        assert result.modified_count == 1
        assert result.upserted_count == 2
        assert sorted(result.upserted_ids.values()) == [2, 7]
        assert result.upserted_ids == {1: 7, 2: 2}


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_queue_reads_like_a_list_over_all_collections(way: str) -> None:
    async with init(Customer, Order) as database:
        await configure_send_way(database.client, way, Customer, Order)
        writer = BulkWriter()
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=2), bulk_writer=writer)
        assert len(writer.operations) == 3
        assert writer.operations[0] is list(writer.operations)[0]
        assert len(writer.operations[1:]) == 2
        assert writer.operations == list(writer.operations)
        assert writer.operations == writer.operations
        assert writer.operations != 5


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_clearing_queue_empties_all_collections(way: str) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_clr", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()
        writer = BulkWriter()
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        writer.operations.clear()
        assert len(writer.operations) == 0
        assert_empty_result(await writer.commit())
        assert log.commands == []


@pytest.mark.unit
def test_namespace_is_set_on_copy_without_mutating_original() -> None:
    original: InsertOne[Mapping[Any, Any]] = InsertOne({"_id": 1})
    named = _with_namespace(original, "db.coll")
    assert named is not original
    assert named == InsertOne({"_id": 1}, namespace="db.coll")
    assert original == InsertOne({"_id": 1})
    own: InsertOne[Mapping[Any, Any]] = InsertOne(
        {"_id": 1}, namespace="db.other"
    )
    assert _with_namespace(own, "db.coll") is own


@pytest.mark.unit
def test_with_namespace_docstring_references_current_test_path() -> None:
    doc = _with_namespace.__doc__ or ""
    assert "BEANI-" not in doc
    assert "tests/bulk_writer/test_groups.py" not in doc
    assert "tests/odm/bulk_writer/test_groups_and_skips.py" in doc


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_concurrent_commits_send_operations_once(way: str) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_conc", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        log.clear()
        writer = BulkWriter()
        await Customer.insert_one(Customer(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        first, second = await asyncio.gather(writer.commit(), writer.commit())
        assert first is not None
        assert_empty_result(second)
        assert first.inserted_count == 2
        assert await Customer.count() == 1
        assert len(log.commands) == (1 if way == "client_bulk_write" else 2)


async def test_second_commit_continues_after_first_failed() -> None:
    db_name = unique_database_name("bw_retry")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        try:
            database: AsyncDatabase[Any] = client[db_name]
            await init_on(database, Customer, Order)
            await configure_send_way(client, "queues", Customer, Order)
            namespace = f"{db_name}.{Order.beanie_model.collection_name}"
            async with failpoint(
                client,
                mode={"times": 1},
                data={
                    "failCommands": ["insert", "update", "delete"],
                    "namespace": namespace,
                    "errorCode": 8,
                    "blockConnection": True,
                    "blockTimeMS": 50,
                },
            ):
                writer = BulkWriter()
                writer._add_operation(
                    Customer, InsertOne({"_id": 1, "name": "a"})
                )
                writer._add_operation(Order, InsertOne({"_id": 1, "total": 1}))
                outcomes = await asyncio.gather(
                    writer.commit(), writer.commit(), return_exceptions=True
                )
            assert isinstance(outcomes[0], OperationFailure)
            first_text = str(outcomes[0])
            assert (
                f"Applied collections: {Customer.beanie_model.collection_name}."
                in first_text
            )
            assert (
                f"Not applied: {Order.beanie_model.collection_name}."
                in first_text
            )
            assert isinstance(outcomes[1], WriterResult)
            assert outcomes[1].inserted_count == 1
            assert await Customer.count() == 1
            assert await Order.count() == 1
            assert len(writer.operations) == 0
        finally:
            await client.drop_database(db_name)


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_writers_do_not_wait_for_each_other(way: str) -> None:
    async with init(Customer, Order, Item) as database:
        await configure_send_way(database.client, way, Customer, Order, Item)
        first, second = BulkWriter(), BulkWriter()
        await Customer.insert_one(Customer(name="a"), bulk_writer=first)
        await Order.insert_one(Order(total=1), bulk_writer=first)
        await Customer.insert_one(Customer(name="b"), bulk_writer=second)
        await Item.insert_one(Item(sku="s"), bulk_writer=second)
        one, two = await asyncio.gather(first.commit(), second.commit())
        assert one.inserted_count == 2
        assert two.inserted_count == 2
        assert await Customer.count() == 2


async def test_ordered_stops_at_first_failure_and_wraps_driver_error() -> None:
    async with init(Product) as env:
        coll_name = Product.beanie_model.collection_name
        assert coll_name is not None
        coll = env.database[coll_name]
        await coll.create_index([("code", 1)], unique=True)
        await coll.insert_one({"name": "taken", "code": 2})

        writer = BulkWriter(ordered=True)
        writer._add_operation(Product, InsertOne({"name": "one", "code": 1}))
        writer._add_operation(Product, InsertOne({"name": "clash", "code": 2}))
        writer._add_operation(Product, InsertOne({"name": "three", "code": 3}))

        with pytest.raises(BulkWriteError) as caught:
            await writer.commit()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert isinstance(error, ExternalError)
        assert type(error) is not BulkWriteError
        assert isinstance(error.__cause__, BulkWriteError)
        wrapped: Any = caught.value
        assert wrapped.details == error.__cause__.details
        text = str(error)
        assert "Applied collections: none." in text
        assert f"Partly applied: {coll_name}." in text
        assert "Not applied: none." in text
        assert wrapped.applied_collections == []
        assert wrapped.partial_collections == {coll_name: 1}
        assert wrapped.failed_collections == [coll_name]
        stored = [row["name"] async for row in coll.find({}).sort("_id")]
        assert stored == ["taken", "one"]


async def test_unordered_continues_after_first_failure() -> None:
    async with init(Product) as env:
        coll_name = Product.beanie_model.collection_name
        assert coll_name is not None
        coll = env.database[coll_name]
        await coll.create_index([("code", 1)], unique=True)
        await coll.insert_one({"name": "taken", "code": 2})

        writer = BulkWriter(ordered=False)
        writer._add_operation(Product, InsertOne({"name": "one", "code": 1}))
        writer._add_operation(Product, InsertOne({"name": "clash", "code": 2}))
        writer._add_operation(Product, InsertOne({"name": "three", "code": 3}))

        with pytest.raises(BulkWriteError) as caught:
            await writer.commit()
        error: Any = caught.value
        text = str(error)
        assert "Applied collections: none." in text
        assert f"Partly applied: {coll_name}." in text
        assert "Not applied: none." in text
        assert error.applied_collections == []
        assert error.partial_collections == {coll_name: 2}
        assert error.failed_collections == [coll_name]
        stored = sorted([row["name"] async for row in coll.find({})])
        assert stored == ["one", "taken", "three"]

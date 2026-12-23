"""Sessions and transactions with `BulkWriter`: refusing per-call `session`
next to `bulk_writer`, writer-level `BulkWriter(session=session)` propagation,
transaction commit/rollback, queue preservation for retry, and transaction
error text."""

from collections.abc import Callable
from typing import Any

import pytest
from pymongo import InsertOne
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import NotSupportedError
from tests.support.bulk_writer import WriteCommandLog, configure_send_way
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    scratch_database,
)

pytestmark = pytest.mark.feature


class Customer(Document):
    name: str


class Order(Document):
    total: int = 0


class InventoryItem(Document):
    sku: str = ""


SESSION_CONFLICT_CALLS: dict[
    str, Callable[[AsyncClientSession, BulkWriter, Customer], Any]
] = {
    "insert_one": lambda s, w, d: Customer.insert_one(
        Customer(name="new"), session=s, bulk_writer=w
    ),
    "replace": lambda s, w, d: d.replace(session=s, bulk_writer=w),
    "update": lambda s, w, d: d.update(
        {"$set": {"name": "updated"}}, session=s, bulk_writer=w
    ),
    "delete": lambda s, w, d: d.delete(session=s, bulk_writer=w),
    "find_update": lambda s, w, d: Customer.find_all().update(
        {"$set": {"name": "updated"}}, session=s, bulk_writer=w
    ),
    "find_delete": lambda s, w, d: Customer.find_all().delete(
        session=s, bulk_writer=w
    ),
    "find_one_update": lambda s, w, d: Customer.find_one().update(
        {"$set": {"name": "updated"}}, session=s, bulk_writer=w
    ),
    "find_one_delete": lambda s, w, d: Customer.find_one().delete(
        session=s, bulk_writer=w
    ),
    "find_one_replace": lambda s, w, d: Customer.find_one().replace_one(
        Customer(name="replaced"), session=s, bulk_writer=w
    ),
}


async def _row_ids(model: type[Document]) -> list[Any]:
    found = await model.get_pymongo_collection().find().to_list()
    return sorted(row["_id"] for row in found)


@pytest.mark.parametrize("method", sorted(SESSION_CONFLICT_CALLS))
async def test_a_session_next_to_a_writer_is_refused(method: str) -> None:
    async with init(Customer) as env:
        saved = await Customer(name="seed").insert()
        async with env.client.start_session() as session:
            writer = BulkWriter()
            with pytest.raises(
                NotSupportedError, match=r"BulkWriter\(session="
            ) as caught:
                await SESSION_CONFLICT_CALLS[method](session, writer, saved)
            assert "BulkWriter(session=session)" in caught.value.beanie_hint
            assert writer.operations == []


async def test_add_operation_with_a_session_is_refused() -> None:
    async with init(Order) as env, env.client.start_session() as session:
        writer = BulkWriter()
        with pytest.raises(
            NotSupportedError, match=r"BulkWriter\(session="
        ) as caught:
            writer._add_operation(
                Order, InsertOne({"_id": 1}), session=session
            )
        assert "BulkWriter(session=session)" in caught.value.beanie_hint
        assert writer.operations == []


async def test_a_writer_without_a_session_takes_calls_without_one() -> None:
    async with init(Customer):
        saved = await Customer(name="seed").insert()
        writer = BulkWriter()
        await saved.update({"$set": {"name": "updated"}}, bulk_writer=writer)
        await Customer.find_all().delete(bulk_writer=writer)
        assert len(writer.operations) == 2
        await writer.commit()
        assert await Customer.count() == 0


@pytest.mark.replica_set
@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_session_of_the_writer_runs_every_request_in_one_transaction(
    way: str,
) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_tx", listeners=[log]) as database:
        client = database.client
        await require_replica_set(client)
        await init_on(database, Customer, Order)
        await configure_send_way(client, way, Customer, Order)
        async with (
            client.start_session() as session,
            await session.start_transaction(),
        ):
            writer = BulkWriter(session=session)
            await Customer.insert_one(
                Customer(name="alice"), bulk_writer=writer
            )
            await Order.insert_one(Order(total=1), bulk_writer=writer)
            await writer.commit()
            session_id = session.session_id
            inside = Customer.get_pymongo_collection()
            assert await inside.count_documents({}, session=session) == 1
            assert await Customer.count() == 0
        assert await Customer.count() == 1
        assert await Order.count() == 1
        assert log.commands
        for _, cmd in log.commands:
            assert cmd["lsid"] == session_id
            assert cmd["autocommit"] is False


@pytest.mark.replica_set
@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_failure_in_a_transaction_applies_nothing_and_keeps_the_queue(
    way: str,
) -> None:
    async with init(Customer, Order, InventoryItem) as env:
        await require_replica_set(env.client)
        await configure_send_way(
            env.client, way, Customer, Order, InventoryItem
        )
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        async with env.client.start_session() as session:
            writer = BulkWriter(session=session)
            writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
            writer._add_operation(Order, InsertOne({"_id": 1, "total": 0}))
            writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
            writer._add_operation(
                InventoryItem, InsertOne({"_id": 1, "sku": "s"})
            )
            with pytest.raises(OperationFailure):
                async with await session.start_transaction():
                    await writer.commit()
        assert await _row_ids(Customer) == []
        assert await _row_ids(Order) == [2]
        assert await _row_ids(InventoryItem) == []
        assert len(writer.operations) == 4
        await Order.get_pymongo_collection().delete_one({"_id": 2})
        async with env.client.start_session() as session:
            writer.session = session
            async with await session.start_transaction():
                await writer.commit()
        assert await _row_ids(Customer) == [1]
        assert await _row_ids(Order) == [1, 2]
        assert await _row_ids(InventoryItem) == [1]
        assert writer.operations == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_without_a_session_nothing_runs_in_a_transaction(
    way: str,
) -> None:
    log = WriteCommandLog()
    async with scratch_database("bw_no_tx", listeners=[log]) as database:
        await init_on(database, Customer, Order)
        await configure_send_way(database.client, way, Customer, Order)
        writer = BulkWriter()
        await Customer.insert_one(Customer(name="alice"), bulk_writer=writer)
        await Order.insert_one(Order(total=1), bulk_writer=writer)
        await writer.commit()
        assert log.commands
        for _, cmd in log.commands:
            assert "autocommit" not in cmd
            assert "startTransaction" not in cmd


@pytest.mark.replica_set
@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_error_text_says_nothing_is_applied_in_a_transaction(
    way: str,
) -> None:
    async with init(Customer, Order) as env:
        await require_replica_set(env.client)
        await configure_send_way(env.client, way, Customer, Order)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        async with env.client.start_session() as session:
            writer = BulkWriter(session=session)
            writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
            writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
            with pytest.raises(
                OperationFailure, match="transaction"
            ) as caught:
                async with await session.start_transaction():
                    await writer.commit()
        assert "Applied collections: none" in str(caught.value)


@pytest.mark.replica_set
@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_ordered_failure_in_a_transaction_names_no_rows_in_its_text(
    way: str,
) -> None:
    async with init(Customer, Order) as env:
        await require_replica_set(env.client)
        await configure_send_way(env.client, way, Customer, Order)
        await Order.get_pymongo_collection().insert_one({"_id": 3, "total": 9})
        async with env.client.start_session() as session:
            writer = BulkWriter(ordered=True, session=session)
            writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
            writer._add_operation(Customer, InsertOne({"_id": 2, "name": "b"}))
            writer._add_operation(Order, InsertOne({"_id": 4, "total": 0}))
            writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
            with pytest.raises(OperationFailure) as caught:
                async with await session.start_transaction():
                    await writer.commit()
        cause = caught.value.__cause__
        assert isinstance(cause, OperationFailure)
        assert cause.details is not None
        assert cause.details["nInserted"] >= 1
        assert "Rows so far" not in str(caught.value)
        assert await _row_ids(Customer) == []
        assert await _row_ids(Order) == [3]

"""Failure recovery, partial commit trimming, retry, server fault handling,
queue-global error indices, and multi-batch count/upsert aggregation on
`BulkWriter`."""

import re
from collections.abc import Iterable, Mapping
from typing import Any

import pytest
from bson.errors import InvalidDocument
from pymongo import InsertOne, UpdateOne
from pymongo.errors import (
    AutoReconnect,
    BulkWriteError,
    ClientBulkWriteException,
    OperationFailure,
)

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, ExternalError
from tests.support.bulk_writer import assert_empty_result, configure_send_way
from tests.support.database import (
    init,
    init_with_client_options,
    require_server_version,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class Customer(Document):
    name: str


class Order(Document):
    total: int = 0


class Item(Document):
    sku: str = ""


FAILURES: dict[str, dict[str, Any]] = {
    "connection": {"closeConnection": True},
    "write_concern": {
        "writeConcernError": {
            "code": 64,
            "codeName": "WriteConcernFailed",
            "errmsg": "wc",
        }
    },
    "top_level": {"errorCode": 8, "errorLabels": []},
}


def _failpoint_data(
    database_name: str, target: str, kind: str
) -> dict[str, object]:
    data: dict[str, object] = {
        "failCommands": (
            ["bulkWrite"]
            if target == "client"
            else ["insert", "update", "delete"]
        ),
        **FAILURES[kind],
    }
    if target != "client":
        data["namespace"] = f"{database_name}.{target}"
    return data


def _outcome(error: BaseException) -> list[set[str]]:
    text = str(error)
    found = re.search(
        r"Applied collections: (.*?)\. Partly applied: (.*?)\. "
        r"Not applied: (.*?)\.",
        text,
    )
    assert found, text
    return [
        set() if part == "none" else set(part.split(", "))
        for part in found.groups()
    ]


def _keys(writer: BulkWriter) -> list[Any]:
    return [
        op._doc["_id"] for op in writer.operations if isinstance(op, InsertOne)
    ]


async def _rows(model: type[Document]) -> list[Any]:
    found = await model.get_pymongo_collection().find().to_list()
    return sorted(row["_id"] for row in found)


def _fill(
    writer: BulkWriter,
    orders: Iterable[int],
    customers: Iterable[int] = (1,),
    items: Iterable[int] = (1,),
) -> None:
    for key in customers:
        writer._add_operation(Customer, InsertOne({"_id": key, "name": "c"}))
    for key in orders:
        writer._add_operation(Order, InsertOne({"_id": key, "total": 0}))
    for key in items:
        writer._add_operation(Item, InsertOne({"_id": key, "sku": "s"}))


async def _commit_expecting_bulk_error(
    writer: BulkWriter,
) -> tuple[OperationFailure, Mapping[str, Any]]:
    with pytest.raises(OperationFailure) as caught:
        await writer.commit()
    cause = caught.value.__cause__
    assert isinstance(cause, BulkWriteError)
    return caught.value, cause.details


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_failure_in_the_middle_collection_ordered(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        _fill(writer, orders=(1, 2, 3))
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        error = caught.value
        assert isinstance(error, BeanieError)
        assert isinstance(error, ExternalError)
        assert isinstance(error.__cause__, BulkWriteError)
        assert "Applied collections" not in str(error.__cause__)
        applied, partly, not_applied = _outcome(error)
        assert applied == {Customer.beanie_model.collection_name}
        assert partly == {Order.beanie_model.collection_name}
        assert not_applied == {Item.beanie_model.collection_name}
        assert await _rows(Customer) == [1]
        assert await _rows(Order) == [1, 2]
        assert await _rows(Item) == []
        assert _keys(writer) == [2, 3, 1]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_repeated_commit_continues_from_the_failure(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        orders = Order.get_pymongo_collection()
        await orders.insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        _fill(writer, orders=(1, 2, 3))
        with pytest.raises(OperationFailure):
            await writer.commit()
        await orders.delete_one({"_id": 2})
        result = await writer.commit()
        assert result is not None
        assert result.inserted_count == 3
        assert await _rows(Customer) == [1]
        assert await _rows(Order) == [1, 2, 3]
        assert await _rows(Item) == [1]
        assert writer.operations == []
        assert_empty_result(await writer.commit())


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_failure_in_the_first_collection_applies_nothing_before_it(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Customer.get_pymongo_collection().insert_one(
            {"_id": 1, "name": "x"}
        )
        writer = BulkWriter()
        _fill(writer, orders=(5,), customers=(1, 2))
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        applied, partly, not_applied = _outcome(caught.value)
        assert applied == set()
        assert partly == set()
        assert not_applied == {
            Customer.beanie_model.collection_name,
            Order.beanie_model.collection_name,
            Item.beanie_model.collection_name,
        }
        assert await _rows(Order) == []
        assert len(writer.operations) == 4


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_failure_in_the_last_collection(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Item.get_pymongo_collection().insert_one({"_id": 2, "sku": "x"})
        writer = BulkWriter()
        _fill(writer, orders=(5,), items=(1, 2, 3))
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        applied, partly, not_applied = _outcome(caught.value)
        assert applied == {
            Customer.beanie_model.collection_name,
            Order.beanie_model.collection_name,
        }
        assert partly == {Item.beanie_model.collection_name}
        assert not_applied == set()
        assert await _rows(Customer) == [1]
        assert await _rows(Order) == [5]
        assert await _rows(Item) == [1, 2]
        assert _keys(writer) == [2, 3]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_unordered_writer_keeps_only_the_failed_operations(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter(ordered=False)
        _fill(writer, orders=(1, 2, 3))
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        assert await _rows(Customer) == [1]
        assert await _rows(Order) == [1, 2, 3]
        applied, partly, not_applied = _outcome(caught.value)
        assert applied == {
            Customer.beanie_model.collection_name,
            Item.beanie_model.collection_name,
        }
        assert partly == {Order.beanie_model.collection_name}
        assert await _rows(Item) == [1]
        assert _keys(writer) == [2]
        assert not_applied == set()


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_error_is_a_bulk_write_error_on_every_way(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        _fill(writer, orders=(1, 2, 3))
        with pytest.raises(BulkWriteError) as caught:
            await writer.commit()
        details = caught.value.details
        assert len(details["writeErrors"]) == 1
        assert details["nInserted"] == 2


async def test_the_driver_error_of_the_client_bulk_write_is_the_cause() -> (
    None
):
    async with init(Customer, Order, Item) as env:
        await configure_send_way(
            env.client, "client_bulk_write", Customer, Order, Item
        )
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        _fill(writer, orders=(1, 2, 3))
        with pytest.raises(BulkWriteError) as caught:
            await writer.commit()
        cause = caught.value.__cause__
        assert cause is not None
        driver = cause.__cause__
        assert isinstance(driver, ClientBulkWriteException)
        assert driver.partial_result is not None
        assert driver.partial_result.inserted_count == 2
        assert driver.write_errors is not None
        assert len(driver.write_errors) == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_failure_in_a_block_is_raised_and_keeps_the_rest(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        with pytest.raises(OperationFailure):
            async with writer:
                _fill(writer, orders=(1, 2), items=())
        assert await _rows(Customer) == [1]
        assert _keys(writer) == [2]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_same_failure_comes_again_on_every_commit(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        _fill(writer, orders=(2,), customers=(), items=())
        for _ in range(2):
            with pytest.raises(OperationFailure) as caught:
                await writer.commit()
            assert isinstance(caught.value, ExternalError)
            assert _keys(writer) == [2]


async def test_a_document_the_driver_cannot_encode_stops_before_the_server() -> (
    None
):
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, "queues", Customer, Order, Item)
        writer = BulkWriter()
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
        writer._add_operation(Order, InsertOne({"_id": 1, "stuff": object()}))
        writer._add_operation(Item, InsertOne({"_id": 1, "sku": "s"}))
        with pytest.raises(InvalidDocument, match="cannot encode") as caught:
            await writer.commit()
        assert not isinstance(caught.value, ExternalError)
        assert await _rows(Customer) == [1]
        assert _keys(writer) == [1, 1]


async def test_a_write_concern_problem_alone_means_the_collection_is_applied() -> (
    None
):
    async with init_with_client_options(
        Customer,
        Order,
        Item,
        client_options={"appName": unique_app_name()},
    ) as env:
        await configure_send_way(env.client, "queues", Customer, Order, Item)
        order_col = Order.beanie_model.collection_name
        assert order_col is not None
        async with failpoint(
            env.client,
            data=_failpoint_data(
                env.database.name, order_col, "write_concern"
            ),
        ):
            writer = BulkWriter()
            _fill(writer, orders=(1,))
            with pytest.raises(OperationFailure) as caught:
                await writer.commit()
        applied, partly, not_applied = _outcome(caught.value)
        assert applied == {Customer.beanie_model.collection_name, order_col}
        assert partly == set()
        assert not_applied == {Item.beanie_model.collection_name}
        assert _keys(writer) == [1]


async def test_a_lost_connection_comes_as_its_wrapper_with_the_text() -> None:
    async with init_with_client_options(
        Customer,
        Order,
        Item,
        client_options={"appName": unique_app_name()},
    ) as env:
        await configure_send_way(env.client, "queues", Customer, Order, Item)
        order_col = Order.beanie_model.collection_name
        assert order_col is not None
        async with failpoint(
            env.client,
            data=_failpoint_data(env.database.name, order_col, "connection"),
        ):
            writer = BulkWriter()
            _fill(writer, orders=(1, 2))
            with pytest.raises(AutoReconnect) as caught:
                await writer.commit()
        assert isinstance(caught.value, ExternalError)
        assert "connection lost" in str(caught.value)
        assert isinstance(caught.value.__cause__, AutoReconnect)
        assert caught.value.__cause__ is not caught.value
        assert "connection closed" in str(caught.value.__cause__)
        assert "Applied collections" not in str(caught.value.__cause__)
        applied, partly, not_applied = _outcome(caught.value)
        assert applied == {Customer.beanie_model.collection_name}
        assert partly == set()
        assert not_applied == {order_col, Item.beanie_model.collection_name}
        assert _keys(writer) == [1, 2, 1]


async def test_a_lost_connection_on_the_client_path_keeps_everything() -> None:
    async with init_with_client_options(
        Customer,
        Order,
        Item,
        client_options={"appName": unique_app_name()},
    ) as env:
        await require_server_version(env.client, (8, 0))
        async with failpoint(
            env.client,
            data=_failpoint_data(env.database.name, "client", "connection"),
        ):
            writer = BulkWriter()
            _fill(writer, orders=(1,))
            with pytest.raises(OperationFailure) as caught:
                await writer.commit()
        converted = caught.value.__cause__
        assert isinstance(converted, BulkWriteError)
        assert isinstance(converted.__cause__, ClientBulkWriteException)
        assert isinstance(converted.__cause__.details["error"], AutoReconnect)
        assert _outcome(caught.value)[0] == set()
        assert len(writer.operations) == 3


async def test_a_client_bulk_write_that_applied_nothing_keeps_everything() -> (
    None
):
    async with init_with_client_options(
        Customer,
        Order,
        Item,
        client_options={"appName": unique_app_name()},
    ) as env:
        await require_server_version(env.client, (8, 0))
        async with failpoint(
            env.client,
            data=_failpoint_data(env.database.name, "client", "top_level"),
        ):
            writer = BulkWriter()
            _fill(writer, orders=(1,))
            with pytest.raises(OperationFailure) as caught:
                await writer.commit()
        assert isinstance(caught.value, ExternalError)
        assert _outcome(caught.value)[0] == set()
        assert len(writer.operations) == 3


async def test_a_failure_between_batches_leaves_the_applied_batches_applied() -> (
    None
):
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, "queues", Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        writer._add_operation(Order, InsertOne({"_id": 1, "total": 0}))
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
        writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
        writer._add_operation(Customer, InsertOne({"_id": 2, "name": "c"}))
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        assert await _rows(Order) == [1, 2]
        assert await _rows(Customer) == [1]
        applied, partly, not_applied = _outcome(caught.value)
        assert applied == set()
        assert partly == {
            Order.beanie_model.collection_name,
            Customer.beanie_model.collection_name,
        }
        assert not_applied == set()
        assert _keys(writer) == [2, 2]


async def test_a_failure_in_the_middle_of_a_batch_keeps_the_rest_of_it() -> (
    None
):
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, "queues", Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter()
        for key in (1, 2, 3):
            writer._add_operation(Order, InsertOne({"_id": key, "total": 0}))
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
        with pytest.raises(OperationFailure):
            await writer.commit()
        assert await _rows(Order) == [1, 2]
        assert _keys(writer) == [2, 3, 1]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_unordered_writer_goes_on_after_a_failed_batch_on_both_ways(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Customer.get_pymongo_collection().insert_one(
            {"_id": 1, "name": "x"}
        )
        await Order.get_pymongo_collection().insert_one({"_id": 5, "total": 9})
        writer = BulkWriter(ordered=False)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "dup"}))
        writer._add_operation(Customer, InsertOne({"_id": 2, "name": "ok"}))
        writer._add_operation(Order, InsertOne({"_id": 5, "total": 0}))
        writer._add_operation(Item, InsertOne({"_id": 7, "sku": "s"}))
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        assert await _rows(Customer) == [1, 2]
        assert await _rows(Order) == [5]
        assert await _rows(Item) == [7]
        assert _keys(writer) == [1, 5]
        applied, partly, not_applied = _outcome(caught.value)
        assert applied == {Item.beanie_model.collection_name}
        assert partly == {Customer.beanie_model.collection_name}
        assert not_applied == {Order.beanie_model.collection_name}
        assert caught.value.details is not None
        assert len(caught.value.details["writeErrors"]) == 2


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_ordered_writer_stops_at_the_first_failed_batch(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Customer.get_pymongo_collection().insert_one(
            {"_id": 1, "name": "x"}
        )
        writer = BulkWriter(ordered=True)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "dup"}))
        writer._add_operation(Item, InsertOne({"_id": 7, "sku": "s"}))
        with pytest.raises(OperationFailure):
            await writer.commit()
        assert await _rows(Item) == []
        assert _keys(writer) == [1, 7]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_one_collection_fails_in_the_middle_on_both_ways(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        for ordered in (True, False):
            writer = BulkWriter(ordered=ordered)
            _fill(writer, orders=(1, 2, 3), customers=(), items=())
            with pytest.raises(BulkWriteError):
                await writer.commit()
            assert _keys(writer) == ([2, 3] if ordered else [2])
            await Order.get_pymongo_collection().delete_many(
                {"_id": {"$ne": 2}}
            )


async def test_a_client_bulk_write_of_one_collection_that_applied_nothing_keeps_everything() -> (
    None
):
    async with init_with_client_options(
        Customer,
        Order,
        Item,
        client_options={"appName": unique_app_name()},
    ) as env:
        await require_server_version(env.client, (8, 0))
        async with failpoint(
            env.client,
            data=_failpoint_data(env.database.name, "client", "top_level"),
        ):
            writer = BulkWriter()
            _fill(writer, orders=(1,), customers=(), items=())
            with pytest.raises(OperationFailure):
                await writer.commit()
        assert len(writer.operations) == 1


async def test_a_write_concern_problem_alone_means_one_collection_is_applied() -> (
    None
):
    async with init_with_client_options(
        Customer,
        Order,
        Item,
        client_options={"appName": unique_app_name()},
    ) as env:
        await require_server_version(env.client, (8, 0))
        async with failpoint(
            env.client,
            data=_failpoint_data(env.database.name, "client", "write_concern"),
        ):
            writer = BulkWriter()
            _fill(writer, orders=(1, 2), customers=(), items=())
            with pytest.raises(OperationFailure):
                await writer.commit()
        assert len(writer.operations) == 0


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
@pytest.mark.parametrize("ordered", [True, False])
async def test_the_index_of_a_failed_operation_is_its_place_in_the_queue(
    way: str, ordered: bool
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter(ordered=ordered)
        _fill(writer, orders=(1, 2), customers=(1,), items=(1,))
        with pytest.raises(BulkWriteError) as caught:
            await writer.commit()
        assert [i["index"] for i in caught.value.details["writeErrors"]] == [2]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_failed_batches_keep_the_places_in_the_queue(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Customer.get_pymongo_collection().insert_one(
            {"_id": 1, "name": "x"}
        )
        await Item.get_pymongo_collection().insert_one({"_id": 1, "sku": "x"})
        writer = BulkWriter(ordered=False)
        writer._add_operation(Order, InsertOne({"_id": 5, "total": 0}))
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
        writer._add_operation(Item, InsertOne({"_id": 1, "sku": "s"}))
        with pytest.raises(BulkWriteError) as caught:
            await writer.commit()
        assert sorted(
            i["index"] for i in caught.value.details["writeErrors"]
        ) == [1, 2]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_counts_cover_the_successful_batches_too(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter(ordered=False)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
        for key in (1, 2, 3):
            writer._add_operation(Order, InsertOne({"_id": key, "total": 0}))
        writer._add_operation(Item, InsertOne({"_id": 1, "sku": "s"}))
        _, details = await _commit_expecting_bulk_error(writer)
        assert details["nInserted"] == 4
        assert len(details["writeErrors"]) == 1


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_upserted_ids_of_successful_batches_are_kept(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter(ordered=False)
        writer._add_operation(
            Customer,
            UpdateOne({"_id": 7}, {"$set": {"name": "u"}}, upsert=True),
        )
        writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
        writer._add_operation(
            Item, UpdateOne({"_id": 8}, {"$set": {"sku": "u"}}, upsert=True)
        )
        _, details = await _commit_expecting_bulk_error(writer)
        assert details["nUpserted"] == 2
        assert {(row["index"], row["_id"]) for row in details["upserted"]} == {
            (0, 7),
            (2, 8),
        }


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_text_names_the_counts(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter(ordered=False)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
        writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
        writer._add_operation(
            Item, UpdateOne({"_id": 8}, {"$set": {"sku": "u"}}, upsert=True)
        )
        error, _ = await _commit_expecting_bulk_error(writer)
        assert "1 inserted" in str(error)
        assert "1 upserted" in str(error)


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_upserted_ids_are_listed_with_one_collection(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter(ordered=False)
        writer._add_operation(
            Order, UpdateOne({"_id": 7}, {"$set": {"total": 1}}, upsert=True)
        )
        writer._add_operation(Order, InsertOne({"_id": 5, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
        writer._add_operation(
            Order, UpdateOne({"_id": 8}, {"$set": {"total": 1}}, upsert=True)
        )
        _, details = await _commit_expecting_bulk_error(writer)
        assert details["nUpserted"] == 2
        assert {(row["index"], row["_id"]) for row in details["upserted"]} == {
            (0, 7),
            (3, 8),
        }


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_ordered_writer_counts_the_rows_of_the_earlier_collections(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        writer = BulkWriter(ordered=True)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        writer._add_operation(Customer, InsertOne({"_id": 2, "name": "b"}))
        writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 3, "total": 1}))
        writer._add_operation(Order, InsertOne({"_id": 4, "total": 2}))
        error, details = await _commit_expecting_bulk_error(writer)
        assert details["nInserted"] == 3
        assert "Rows so far: 3 inserted" in str(error)
        assert await Customer.count() == 2
        assert await Order.count() == 1

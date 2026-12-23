"""`WriterResult` fields across single-collection, multi-collection, and empty
bulk writer commits on both the MongoDB 8+ client bulk write path and the
per-collection batch path."""

import pytest
from pymongo import DeleteOne, InsertOne, UpdateOne
from pymongo.results import BulkWriteResult, ClientBulkWriteResult

from beanie import Document
from beanie.bulk import BulkWriter, WriterResult
from tests.support.bulk_writer import assert_empty_result, configure_send_way
from tests.support.database import init

pytestmark = pytest.mark.feature


class Customer(Document):
    name: str


class Order(Document):
    total: int = 0


class InventoryItem(Document):
    sku: str = ""


COUNTS = (
    "inserted_count",
    "matched_count",
    "modified_count",
    "deleted_count",
    "upserted_count",
)


def extract_counts(result: WriterResult) -> dict[str, int | None]:
    return {name: getattr(result, name) for name in COUNTS}


async def seed_rows() -> None:
    await Customer.get_pymongo_collection().insert_one({"_id": 1, "name": "a"})
    await Order.get_pymongo_collection().insert_one({"_id": 1, "total": 1})


def queue_mixed_operations(writer: BulkWriter) -> None:
    writer._add_operation(Customer, InsertOne({"_id": 2, "name": "b"}))
    writer._add_operation(Order, UpdateOne({"_id": 1}, {"$set": {"total": 5}}))
    writer._add_operation(
        InventoryItem,
        UpdateOne({"_id": 9}, {"$set": {"sku": "x"}}, upsert=True),
    )
    writer._add_operation(Customer, DeleteOne({"_id": 1}))
    writer._add_operation(Customer, InsertOne({"_id": 3, "name": "c"}))


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_several_collections_give_same_counts_on_both_ways(
    way: str,
) -> None:
    async with init(Customer, Order, InventoryItem) as env:
        await configure_send_way(
            env.client, way, Customer, Order, InventoryItem
        )
        await seed_rows()
        writer = BulkWriter()
        queue_mixed_operations(writer)
        result = await writer.commit()
        assert isinstance(result, WriterResult)
        assert result.acknowledged is True
        assert extract_counts(result) == {
            "inserted_count": 2,
            "matched_count": 1,
            "modified_count": 1,
            "deleted_count": 1,
            "upserted_count": 1,
        }
        assert result.upserted_ids == {2: 9}
        assert result.by_collection == {
            Customer.beanie_model.collection_name: {
                "inserted_count": 2,
                "matched_count": 0,
                "modified_count": 0,
                "deleted_count": 1,
                "upserted_count": 0,
            },
            Order.beanie_model.collection_name: {
                "inserted_count": 0,
                "matched_count": 1,
                "modified_count": 1,
                "deleted_count": 0,
                "upserted_count": 0,
            },
            InventoryItem.beanie_model.collection_name: {
                "inserted_count": 0,
                "matched_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "upserted_count": 1,
            },
        }


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_batches_on_queue_way_and_client_result_on_mongo_8(
    way: str,
) -> None:
    async with init(Customer, Order, InventoryItem) as env:
        await configure_send_way(
            env.client, way, Customer, Order, InventoryItem
        )
        await seed_rows()
        writer = BulkWriter()
        queue_mixed_operations(writer)
        result = await writer.commit()
        if way == "client_bulk_write":
            assert result.batches == []
            assert isinstance(result.client_result, ClientBulkWriteResult)
        else:
            assert result.client_result is None
            # customers, orders, items, customers: a collection can appear twice
            assert len(result.batches) == 4
            assert all(isinstance(b, BulkWriteResult) for b in result.batches)
            assert [b.inserted_count for b in result.batches] == [1, 0, 0, 1]
            assert [b.deleted_count for b in result.batches] == [0, 0, 0, 1]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_one_collection_has_the_same_fields(way: str) -> None:
    async with init(Customer) as env:
        await configure_send_way(env.client, way, Customer)
        writer = BulkWriter()
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        writer._add_operation(Customer, InsertOne({"_id": 2, "name": "b"}))
        result = await writer.commit()
        assert isinstance(result, WriterResult)
        assert result.inserted_count == 2
        assert result.acknowledged is True
        if way == "client_bulk_write":
            assert isinstance(result.client_result, ClientBulkWriteResult)
            assert result.batches == []
        else:
            assert result.client_result is None
            assert len(result.batches) == 1
        assert result.by_collection == {
            Customer.beanie_model.collection_name: {
                "inserted_count": 2,
                "matched_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "upserted_count": 0,
            }
        }


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_empty_queue_returns_empty_writer_result(way: str) -> None:
    async with init(Customer) as env:
        await configure_send_way(env.client, way, Customer)
        assert_empty_result(await BulkWriter().commit())

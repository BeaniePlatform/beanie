"""Contract for `BulkWriter` failure attributes (`applied_collections`,
`partial_collections`, `failed_collections`, `driver_result`), untouched
driver causes, outcome text, and secret/key redaction from wrapped errors."""

from typing import Any

import pytest
from pymongo import IndexModel, InsertOne
from pymongo.errors import (
    BulkWriteError,
    ClientBulkWriteException,
    OperationFailure,
)
from pymongo.results import BulkWriteResult, ClientBulkWriteResult

from beanie import Document
from beanie._odm.bulk import WriterResult, _as_bulk_write_error, _merged_error
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, ExternalError
from beanie.fields import Sensitive
from tests.support.bulk_writer import configure_send_way
from tests.support.database import init, require_replica_set

pytestmark = pytest.mark.contract

SECRET_EMAIL = "cy.secret@example.com"


class Customer(Document):
    name: str


class Order(Document):
    total: int = 0


class Item(Document):
    sku: str = ""


class Lead(Document):
    email: Sensitive[str]

    class Settings:
        indexes = [IndexModel([("email", 1)], unique=True)]


class Contact(Document):
    email: str

    class Settings:
        indexes = [IndexModel([("email", 1)], unique=True)]


class Partner(Document):
    email: str

    class Settings:
        indexes = [IndexModel([("email", 1)], unique=True)]


def _error_attr(error: BaseException, name: str) -> Any:
    return getattr(error, name)


async def _commit_expecting_error(writer: BulkWriter) -> OperationFailure:
    with pytest.raises(OperationFailure) as caught:
        await writer.commit()
    return caught.value


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_ordered_failure_in_the_middle_names_what_was_applied(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 3, "total": 9})
        writer = BulkWriter(ordered=True)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        writer._add_operation(Customer, InsertOne({"_id": 2, "name": "b"}))
        writer._add_operation(Order, InsertOne({"_id": 4, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 5, "total": 0}))
        writer._add_operation(Item, InsertOne({"_id": 1, "sku": "s"}))
        error = await _commit_expecting_error(writer)
        assert _error_attr(error, "applied_collections") == [
            Customer.beanie_model.collection_name
        ]
        assert _error_attr(error, "partial_collections") == {
            Order.beanie_model.collection_name: 1
        }
        assert _error_attr(error, "failed_collections") == [
            Order.beanie_model.collection_name
        ]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_an_unordered_failure_names_the_collections_that_went_on(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        writer = BulkWriter(ordered=False)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
        writer._add_operation(Item, InsertOne({"_id": 1, "sku": "s"}))
        error = await _commit_expecting_error(writer)
        assert _error_attr(error, "applied_collections") == [
            Customer.beanie_model.collection_name,
            Item.beanie_model.collection_name,
        ]
        assert _error_attr(error, "partial_collections") == {
            Order.beanie_model.collection_name: 1
        }
        assert _error_attr(error, "failed_collections") == [
            Order.beanie_model.collection_name
        ]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_driver_result_is_the_answer_of_the_driver_of_the_way(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 3, "total": 9})
        writer = BulkWriter(ordered=True)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        writer._add_operation(Customer, InsertOne({"_id": 2, "name": "b"}))
        writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
        error = await _commit_expecting_error(writer)
        driver_result = _error_attr(error, "driver_result")
        if way == "client_bulk_write":
            assert isinstance(driver_result, ClientBulkWriteResult)
            assert driver_result.inserted_count == 2
        else:
            assert [type(result) for result in driver_result] == [
                BulkWriteResult
            ]
            assert driver_result[0].inserted_count == 2


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_attributes_are_there_when_nothing_was_applied(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Customer.get_pymongo_collection().insert_one(
            {"_id": 1, "name": "x"}
        )
        writer = BulkWriter()
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        writer._add_operation(Order, InsertOne({"_id": 1, "total": 0}))
        error = await _commit_expecting_error(writer)
        assert _error_attr(error, "applied_collections") == []
        assert _error_attr(error, "partial_collections") == {}
        assert _error_attr(error, "failed_collections") == [
            Customer.beanie_model.collection_name
        ]


@pytest.mark.replica_set
@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_in_a_transaction_nothing_is_applied_but_the_failure_is_named(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await require_replica_set(env.client)
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 3, "total": 9})
        async with env.client.start_session() as session:
            writer = BulkWriter(ordered=True, session=session)
            writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
            writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
            with pytest.raises(OperationFailure) as caught:
                async with await session.start_transaction():
                    await writer.commit()
        error = caught.value
        assert (
            "The write ran in a transaction: nothing is applied and the queue "
            "is kept." in str(error)
        )
        assert _error_attr(error, "applied_collections") == []
        assert _error_attr(error, "partial_collections") == {}
        assert _error_attr(error, "failed_collections") == [
            Order.beanie_model.collection_name
        ]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_error_is_the_wrapped_driver_class_with_the_driver_cause(
    way: str,
) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Customer.get_pymongo_collection().insert_one(
            {"_id": 1, "name": "x"}
        )
        writer = BulkWriter()
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        error = await _commit_expecting_error(writer)
        assert isinstance(error, BeanieError)
        assert type(error).__module__.startswith("beanie")
        assert isinstance(error.__cause__, OperationFailure)
        assert error.__cause__ is not error


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_driver_result_of_an_unordered_writer(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 3, "total": 9})
        writer = BulkWriter(ordered=False)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "a"}))
        writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
        error = await _commit_expecting_error(writer)
        driver_result = _error_attr(error, "driver_result")
        if way == "client_bulk_write":
            assert driver_result.inserted_count == 1
        else:
            assert [result.inserted_count for result in driver_result] == [1]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_failures_in_one_collection_name_it_once(way: str) -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, way, Customer, Order, Item)
        await Order.get_pymongo_collection().insert_many(
            [{"_id": 3, "total": 9}, {"_id": 4, "total": 9}]
        )
        writer = BulkWriter(ordered=False)
        writer._add_operation(Order, InsertOne({"_id": 3, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 4, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 5, "total": 0}))
        error = await _commit_expecting_error(writer)
        order_col = Order.beanie_model.collection_name
        assert _error_attr(error, "failed_collections") == [order_col]
        assert _error_attr(error, "partial_collections") == {order_col: 1}


async def test_the_driver_error_keeps_the_places_of_its_batch() -> None:
    async with init(Customer, Order, Item) as env:
        await configure_send_way(env.client, "queues", Customer, Order, Item)
        await Order.get_pymongo_collection().insert_one({"_id": 2, "total": 9})
        await Item.get_pymongo_collection().insert_one({"_id": 5, "sku": "x"})
        writer = BulkWriter(ordered=False)
        writer._add_operation(Customer, InsertOne({"_id": 1, "name": "c"}))
        writer._add_operation(Order, InsertOne({"_id": 1, "total": 0}))
        writer._add_operation(Order, InsertOne({"_id": 2, "total": 0}))
        writer._add_operation(Item, InsertOne({"_id": 5, "sku": "s"}))
        with pytest.raises(OperationFailure) as caught:
            await writer.commit()
        merged = caught.value.__cause__
        assert isinstance(merged, BulkWriteError)
        assert sorted(e["index"] for e in merged.details["writeErrors"]) == [
            2,
            3,
        ]
        assert merged.__cause__ is not None
        driver_error = merged.__cause__.__cause__
        assert isinstance(driver_error, BulkWriteError)
        assert driver_error is not merged
        assert [e["index"] for e in driver_error.details["writeErrors"]] == [1]


def test_merged_error_adds_the_batches_that_went_through() -> None:
    def failure(index: int) -> BulkWriteError:
        return BulkWriteError(
            {
                "writeErrors": [
                    {"index": index, "code": 11000, "errmsg": "d"}
                ],
                "writeConcernErrors": [],
                "upserted": [],
                "nInserted": 1,
                "nUpserted": 0,
                "nMatched": 0,
                "nModified": 0,
                "nRemoved": 0,
            }
        )

    first, second = failure(2), failure(5)
    done = WriterResult(inserted_count=3, upserted_count=1)
    done.upserted_ids[0] = "a"
    done.batches.append(BulkWriteResult({"nInserted": 3}, acknowledged=True))
    merged = _merged_error([first, second], done)
    details = merged.details
    assert details["nInserted"] == 3 + 1 + 1
    assert details["nUpserted"] == 1
    assert details["upserted"] == [{"index": 0, "_id": "a"}]
    assert [e["index"] for e in details["writeErrors"]] == [2, 5]
    assert merged.__cause__ is first
    assert first.details["writeErrors"][0]["index"] == 2
    assert first.details["nInserted"] == 1


def test_merged_error_of_one_failure_and_nothing_else_is_that_error() -> None:
    only = BulkWriteError(
        {
            "writeErrors": [],
            "writeConcernErrors": [],
            "upserted": [],
            "nInserted": 0,
            "nUpserted": 0,
            "nMatched": 0,
            "nModified": 0,
            "nRemoved": 0,
        }
    )
    assert _merged_error([only], WriterResult()) is only


def test_a_client_bulk_write_error_becomes_a_bulk_write_error() -> None:
    driver = ClientBulkWriteException(
        {
            "writeErrors": [
                {"idx": 1, "code": 11000, "errmsg": "dup", "op": {}}
            ],
            "writeConcernErrors": [],
            "nInserted": 1,
            "nUpserted": 0,
            "nMatched": 0,
            "nModified": 0,
            "nDeleted": 0,
            "error": None,
        },
        verbose=False,
    )
    before = repr(driver.details)
    converted = _as_bulk_write_error(driver)
    assert converted.__cause__ is driver
    assert converted.details["nInserted"] == 1
    assert converted.details["nRemoved"] == 0
    assert repr(driver.details) == before


async def test_the_text_says_which_collections_were_not_applied() -> None:
    async with init(Lead):
        await Lead(email=Sensitive("a@example.com")).insert()
        with pytest.raises(ExternalError) as caught:
            async with BulkWriter() as writer:
                await Lead.insert_one(
                    Lead(email=Sensitive("a@example.com")), bulk_writer=writer
                )
        text = str(caught.value)
        assert "Applied collections: none." in text
        assert f"Not applied: {Lead.beanie_model.collection_name}." in text


@pytest.mark.parametrize("ordered", [True, False])
async def test_a_failed_batch_does_not_show_the_value_of_the_key(
    ordered: bool,
) -> None:
    async with init(Contact, Partner):
        await Contact(email=SECRET_EMAIL).insert()
        with pytest.raises(ExternalError) as caught:
            async with BulkWriter(ordered=ordered) as writer:
                await Contact.insert_one(
                    Contact(email=SECRET_EMAIL), bulk_writer=writer
                )
        assert SECRET_EMAIL not in str(caught.value)
        assert SECRET_EMAIL not in repr(caught.value)
        assert str(caught.value).startswith("bulk write failed (code 65)")
        assert SECRET_EMAIL in str(caught.value.__cause__)


async def test_two_failed_batches_do_not_show_the_value_either() -> None:
    async with init(Contact, Partner):
        await Contact(email=SECRET_EMAIL).insert()
        await Partner(email=SECRET_EMAIL).insert()
        writer = BulkWriter(ordered=False)
        await Contact.insert_one(
            Contact(email=SECRET_EMAIL), bulk_writer=writer
        )
        await Partner.insert_one(
            Partner(email=SECRET_EMAIL), bulk_writer=writer
        )
        with pytest.raises(ExternalError) as caught:
            await writer.commit()
        assert SECRET_EMAIL not in str(caught.value)
        assert SECRET_EMAIL not in repr(caught.value)

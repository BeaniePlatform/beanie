"""Examples of contracts/interface/odm-write-bulk.md (#944): BulkWriter,
add_operation(), commit(), operations.

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (`await fresh(...)` becomes the call
of the page).
"""

from typing import Annotated

import pytest
from pymongo import InsertOne, UpdateOne

from beanie import Document
from beanie.actions import Insert, after_event, before_event
from beanie.bulk import BulkWriter
from beanie.database import Database, add_database
from beanie.exceptions import (
    DatabaseMismatchError,
    ExternalError,
    NotSupportedError,
    RevisionConflictError,
)
from beanie.fields import Indexed, Link, WriteRules
from tests.support.database import unique_database_name


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float = 0

    class Settings:
        name = "iface_bulk_products"
        use_revision = True


class Order(Document):
    number: int

    class Settings:
        name = "iface_bulk_orders"


# ------------------------------------------------------------ BulkWriter


async def test_ok_bulk_nothing_is_sent_until_the_block_ends(fresh):
    await fresh(Product)
    async with BulkWriter() as writer:
        await Product.insert_one(Product(name="a"), bulk_writer=writer)
        await Product.insert_one(Product(name="b"), bulk_writer=writer)
        assert len(writer.operations) == 2  # queued
        assert await Product.find_all().count() == 0  # nothing in the base
    assert await Product.find_all().count() == 2  # sent at the end


async def test_ok_bulk_commit_by_hand(fresh):
    await fresh(Product)
    writer = BulkWriter()
    await Product.insert_one(Product(name="a"), bulk_writer=writer)
    result = await writer.commit()  # "send the batch", not a transaction
    assert result.inserted_count == 1
    assert len(writer.operations) == 0  # the queue is empty after commit
    assert await Product.find_all().count() == 1


async def test_ok_bulk_an_error_in_the_block_sends_nothing(fresh):
    await fresh(Product)

    async def work():
        async with BulkWriter() as writer:
            await Product.insert_one(Product(name="a"), bulk_writer=writer)
            raise RuntimeError("something went wrong")

    with pytest.raises(RuntimeError):
        await work()
    assert await Product.find_all().count() == 0  # the queue was not sent


async def test_ok_bulk_operations_of_several_collections_in_order(fresh):
    await fresh(Product, Order)
    async with BulkWriter() as writer:
        await Product.insert_one(Product(name="a"), bulk_writer=writer)
        await Order.insert_one(Order(number=1), bulk_writer=writer)
        await Product.insert_one(Product(name="b"), bulk_writer=writer)
    assert await Product.find_all().count() == 2
    assert await Order.find_all().count() == 1


async def test_ok_bulk_all_kinds_of_operation(fresh):
    await fresh(Product)
    old = await Product(name="old", price=1).insert()
    gone = await Product(name="gone").insert()
    async with BulkWriter() as writer:
        await Product.insert_one(Product(name="new"), bulk_writer=writer)
        old.price = 2
        await old.replace(bulk_writer=writer)
        await gone.delete(bulk_writer=writer)
    names = sorted(p.name for p in await Product.find_all().to_list())
    assert names == ["new", "old"]  # inserted, kept, deleted
    assert (await Product.get(old.id)).price == 2  # replaced


async def test_ok_bulk_result_counts(fresh):
    await fresh(Product)
    await Product.insert_many([Product(name="a"), Product(name="b")])
    writer = BulkWriter()
    await Product.insert_one(Product(name="c"), bulk_writer=writer)
    await Product.find_all().update({"$set": {"price": 1}}, bulk_writer=writer)
    await Product.find(Product.name == "a").delete(bulk_writer=writer)
    result = await writer.commit()
    assert result.inserted_count == 1
    assert result.modified_count == 3  # the pymongo names of the counters
    assert result.deleted_count == 1
    assert result.acknowledged is True


async def test_ok_bulk_empty_commit(fresh):
    await fresh(Product)
    result = await BulkWriter().commit()  # nothing queued
    assert result.inserted_count == 0  # an empty result, not an error
    assert result.acknowledged is True


async def test_ok_bulk_second_commit_sends_nothing(fresh):
    await fresh(Product)
    async with BulkWriter() as writer:
        await Product.insert_one(Product(name="a"), bulk_writer=writer)
        await writer.commit()  # sent here
    # the commit at the end of the block found an empty queue: no second row
    assert await Product.find_all().count() == 1


async def test_ok_bulk_ordered_stops_at_the_first_failure(fresh):
    await fresh(Product)
    await Product(name="dup").insert()
    writer = BulkWriter()  # ordered by default
    await Product.insert_one(Product(name="ok"), bulk_writer=writer)
    await Product.insert_one(Product(name="dup"), bulk_writer=writer)
    await Product.insert_one(Product(name="late"), bulk_writer=writer)
    with pytest.raises(ExternalError):
        await writer.commit()
    names = {p.name for p in await Product.find_all().to_list()}
    assert "ok" in names  # applied before the failure
    assert "late" not in names  # after the failure: not applied
    assert len(writer.operations) == 2  # the failed one and the later one


async def test_ok_bulk_unordered_goes_on_after_a_failure(fresh):
    await fresh(Product)
    await Product(name="dup").insert()
    writer = BulkWriter(ordered=False)
    await Product.insert_one(Product(name="dup"), bulk_writer=writer)
    await Product.insert_one(Product(name="fine"), bulk_writer=writer)
    with pytest.raises(ExternalError):
        await writer.commit()
    names = {p.name for p in await Product.find_all().to_list()}
    assert "fine" in names  # applied although the first one failed
    assert len(writer.operations) == 1  # only the failed one is left


async def test_ok_bulk_after_a_failure_commit_continues(fresh):
    await fresh(Product)
    blocker = await Product(name="dup").insert()
    writer = BulkWriter()
    await Product.insert_one(Product(name="dup"), bulk_writer=writer)
    await Product.insert_one(Product(name="late"), bulk_writer=writer)
    with pytest.raises(ExternalError):
        await writer.commit()
    await blocker.delete()  # remove the reason of the failure
    await writer.commit()  # the failed and the later operations go now
    names = {p.name for p in await Product.find_all().to_list()}
    assert names == {"dup", "late"}


async def test_ok_bulk_hooks_run_when_queued_after_hooks_when_applied(fresh):
    seen = []

    class Logged(Document):
        name: str

        class Settings:
            name = "iface_bulk_logged"

        @before_event(Insert)
        def before(self):
            seen.append("before")

        @after_event(Insert)
        def after(self):
            seen.append("after")

    await fresh(Logged)
    async with BulkWriter() as writer:
        await Logged.insert_one(Logged(name="a"), bulk_writer=writer)
        assert seen == ["before"]  # the before hook ran at the call
    assert seen == ["before", "after"]  # the after hook ran at the commit


async def test_ok_bulk_shared_linked_document_is_queued_once(fresh):
    class Publisher(Document):
        name: str

        class Settings:
            name = "iface_bulk_publishers"

    class Book(Document):
        title: str
        publisher: Link[Publisher]

        class Settings:
            name = "iface_bulk_books"

    await fresh(Publisher, Book)
    shared = Publisher(name="Shared")
    books = [
        Book(title="a", publisher=shared),
        Book(title="b", publisher=shared),
    ]
    async with BulkWriter() as writer:
        await Book.insert_many(
            books, link_rule=WriteRules.WRITE, bulk_writer=writer
        )
        assert len(writer.operations) == 3  # one publisher, two books
    assert await Publisher.find_all().count() == 1


async def test_ok_bulk_session_and_transaction(fresh):
    database = await fresh(Product)
    async with database.client.start_session() as session:
        await session.start_transaction()
        writer = BulkWriter(session=session)  # the session belongs to it
        await Product.insert_one(Product(name="a"), bulk_writer=writer)
        await writer.commit()
        await session.abort_transaction()  # all or nothing
    assert await Product.find_all().count() == 0


async def test_ok_bulk_takes_the_database_when_it_is_made(fresh, cli):
    await fresh(Product)
    other = cli[unique_database_name("iface_bulk_other")]
    await add_database(other, document_models=[Product])
    async with Database(other):
        writer = BulkWriter()  # made in the block: it is for `other`
    await Product.insert_one(Product(name="a"), bulk_writer=writer)  # outside
    await writer.commit()
    assert await Product.find_all().count() == 0  # not the default base
    assert await other["iface_bulk_products"].count_documents({}) == 1
    await cli.drop_database(other.name)


# -------------------------------------------------- add_operation(), errors


async def test_ok_bulk_add_operation_of_the_driver(fresh):
    await fresh(Product)
    writer = BulkWriter()
    writer._add_operation(Product, InsertOne({"name": "raw", "price": 1}))
    writer._add_operation(
        Product, UpdateOne({"name": "raw"}, {"$set": {"price": 2}})
    )
    assert len(writer.operations) == 2
    await writer.commit()
    row = await Product.get_pymongo_collection().find_one({"name": "raw"})
    assert row["price"] == 2  # both ran, in the order of the calls


async def test_err_bulk_add_operation_with_a_session(fresh):
    database = await fresh(Product)
    writer = BulkWriter()
    async with database.client.start_session() as session:
        with pytest.raises(NotSupportedError, match="BulkWriter"):
            writer._add_operation(
                Product, InsertOne({"name": "x"}), session=session
            )
    assert len(writer.operations) == 0  # nothing was queued


async def test_err_bulk_a_document_of_another_database(fresh, cli):
    await fresh(Product)
    stored = await Product(name="a").insert()  # it remembers the default base
    other = cli[unique_database_name("iface_bulk_other2")]
    await add_database(other, document_models=[Product])
    async with Database(other):
        writer = BulkWriter()
    stored.price = 2
    with pytest.raises(DatabaseMismatchError, match="belongs to database"):
        await stored.save(bulk_writer=writer)
    assert len(writer.operations) == 0
    await cli.drop_database(other.name)


async def test_err_bulk_two_writes_of_one_revision_document_second_is_refused(
    fresh,
):
    await fresh(Product)
    product = await Product(name="a", price=1).insert()
    writer = BulkWriter()
    product.price = 2
    await product.replace(bulk_writer=writer)  # queued with revision R1
    await product.set({Product.price: 3}, bulk_writer=writer)  # also R1
    with pytest.raises(RevisionConflictError):
        await writer.commit()  # the set found no row with R1
    assert (await Product.get(product.id)).price == 2  # the set did not apply


async def test_err_bulk_session_together_with_a_bulk_writer(fresh):
    database = await fresh(Product)
    async with database.client.start_session() as session:
        with pytest.raises(NotSupportedError, match="BulkWriter"):
            await Product.insert_one(
                Product(name="a"), session=session, bulk_writer=BulkWriter()
            )


async def test_err_bulk_extra_pymongo_argument_with_insert_many(fresh):
    await fresh(Product)
    async with BulkWriter() as writer:
        with pytest.raises(NotSupportedError):
            await Product.insert_many(
                [Product(name="a")], bulk_writer=writer, ordered=False
            )
        assert len(writer.operations) == 0

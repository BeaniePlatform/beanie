"""Database binding, server-version path selection, `Document.bulk_writer()`
call form, cache invalidation, and transaction session propagation on
`BulkWriter`."""

import inspect
from dataclasses import replace

import pytest
from pymongo import InsertOne
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie._odm import binding
from beanie.bulk import BulkWriter
from beanie.database import Database, add_database
from beanie.exceptions import DatabaseMismatchError
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Customer(Document):
    name: str = ""


class Order(Document):
    total: int = 0


class Invoice(Document):
    amount: int = 0


class Receipt(Document):
    amount: int = 0


class Pen(Document):
    label: str = ""


class CatalogProduct(Document):
    name: str = ""
    code: int = 0


class ForeignProduct(Document):
    name: str = ""


class CachedProduct(Document):
    name: str = ""
    code: int = 0

    class Settings:
        use_cache = True
        cache_expiration_time = 60


def publish_version(model: type[Document], version: int) -> None:
    """Set the bound major version for `model` with no cached client version."""
    entry = binding.bound(model)
    assert entry is not None
    binding.restore(model, replace(entry, database_major_version=version))
    binding.clear_client_versions()


async def queue_inserts(*models: type[Document]) -> BulkWriter:
    writer = BulkWriter()
    for model in models:
        await model.insert_one(model(), bulk_writer=writer)
    return writer


async def test_refused_first_operation_leaves_writer_unbound() -> None:
    async with init(Customer, Order) as env:
        other_name = unique_database_name("bw_other")
        other = env.client[other_name]
        try:
            await add_database(other, document_models=[Customer, Order])
            async with Database(other):
                query = Customer.find(Customer.name == "alice")
            writer = BulkWriter()
            async with Database(env.database):
                with pytest.raises(DatabaseMismatchError) as caught:
                    await query.update(
                        {"$set": {"name": "bob"}}, bulk_writer=writer
                    )
            assert "make one writer for each database" in str(caught.value)
            assert (
                caught.value.beanie_hint
                == "Make one BulkWriter for each database."
            )
            assert len(writer.operations) == 0
            assert writer.object_class is None
            assert writer._database is None
        finally:
            await env.client.drop_database(other_name)


@pytest.mark.unit
async def test_writer_of_classes_on_version_8_sends_in_one_request() -> None:
    async with init(Invoice, Receipt):
        publish_version(Invoice, 8)
        publish_version(Receipt, 8)
        writer = await queue_inserts(Invoice, Receipt)
        assert writer._can_send_in_one_request() is True


@pytest.mark.unit
async def test_writer_of_classes_on_version_7_sends_by_collection() -> None:
    async with init(Invoice, Receipt):
        publish_version(Invoice, 7)
        publish_version(Receipt, 7)
        writer = await queue_inserts(Invoice, Receipt)
        assert writer._can_send_in_one_request() is False


@pytest.mark.unit
async def test_newest_class_version_decides_without_client_version() -> None:
    async with init(Invoice, Receipt):
        publish_version(Invoice, 7)
        publish_version(Receipt, 8)
        writer = await queue_inserts(Invoice, Receipt)
        assert writer._can_send_in_one_request() is True


@pytest.mark.unit
async def test_document_bulk_writer_carries_settings_to_writer() -> None:
    async with init(Pen):
        writer = Pen.bulk_writer(
            ordered=False,
            bypass_document_validation=True,
            comment="audit",
        )
        assert writer.ordered is False
        assert writer.bypass_document_validation is True
        assert writer.comment == "audit"
        assert writer.object_class is Pen
        assert writer.session is None


@pytest.mark.unit
def test_document_bulk_writer_settings_are_keyword_only() -> None:
    parameters = inspect.signature(Document.bulk_writer).parameters
    assert [
        name
        for name, parameter in parameters.items()
        if parameter.kind is not inspect.Parameter.KEYWORD_ONLY
        and name != "cls"
    ] == []


async def test_writer_commits_to_the_database_it_was_made_for() -> None:
    async with scratch_database("bw_primary") as primary:
        other_name = unique_database_name("bw_secondary")
        other = primary.client[other_name]
        try:
            await init_on(primary, CatalogProduct, databases=[other])
            async with Database(other):
                writer = BulkWriter()
                writer._add_operation(
                    CatalogProduct, InsertOne({"name": "in other", "code": 1})
                )
            await writer.commit()
            coll_name = CatalogProduct.beanie_model.collection_name
            assert coll_name is not None
            other_rows = [
                row["name"]
                async for row in other[coll_name].find({}).sort("_id")
            ]
            assert other_rows == ["in other"]
            assert await primary[coll_name].count_documents({}) == 0
        finally:
            await primary.client.drop_database(other_name)


async def test_writer_made_outside_block_is_not_moved_by_later_init() -> None:
    async with scratch_database("bw_first") as first:
        other_name = unique_database_name("bw_later")
        other = first.client[other_name]
        try:
            await init_on(first, CatalogProduct, databases=[other])
            writer = BulkWriter(object_class=CatalogProduct)
            writer._add_operation(
                CatalogProduct, InsertOne({"name": "first db", "code": 1})
            )
            await init_on(other, CatalogProduct)
            await writer.commit()
            coll_name = CatalogProduct.beanie_model.collection_name
            assert coll_name is not None
            first_rows = [
                row["name"]
                async for row in first[coll_name].find({}).sort("_id")
            ]
            assert first_rows == ["first db"]
            assert await other[coll_name].count_documents({}) == 0
        finally:
            await first.client.drop_database(other_name)


async def test_class_of_another_database_is_refused_and_not_queued() -> None:
    async with scratch_database("bw_main") as main:
        other_name = unique_database_name("bw_foreign")
        other = main.client[other_name]
        try:
            await init_on(main, CatalogProduct)
            await init_on(other, ForeignProduct)
            writer = BulkWriter()
            writer._add_operation(
                CatalogProduct, InsertOne({"name": "here", "code": 1})
            )
            with pytest.raises(DatabaseMismatchError) as caught:
                writer._add_operation(
                    ForeignProduct, InsertOne({"name": "there"})
                )
            assert "add_database" in str(caught.value)
            assert len(writer.operations) == 1
        finally:
            await main.client.drop_database(other_name)


async def test_cached_query_results_are_dropped_after_write() -> None:
    async with init(CachedProduct) as env:
        coll_name = CachedProduct.beanie_model.collection_name
        assert coll_name is not None
        coll = env.database[coll_name]
        await coll.insert_one({"name": "before", "code": 1})
        assert [d.name for d in await CachedProduct.find_all().to_list()] == [
            "before"
        ]
        writer = BulkWriter()
        writer._add_operation(
            CachedProduct, InsertOne({"name": "after", "code": 2})
        )
        await writer.commit()
        found = sorted(
            d.name for d in await CachedProduct.find_all().to_list()
        )
        assert found == ["after", "before"]


async def test_failed_commit_drops_cached_results() -> None:
    async with init(CachedProduct) as env:
        coll_name = CachedProduct.beanie_model.collection_name
        assert coll_name is not None
        coll = env.database[coll_name]
        await coll.create_index([("code", 1)], unique=True)
        await coll.insert_one({"name": "before", "code": 1})
        cached = await CachedProduct.find_all().to_list()
        assert [d.name for d in cached] == ["before"]
        writer = BulkWriter(ordered=True)
        writer._add_operation(
            CachedProduct, InsertOne({"name": "new", "code": 2})
        )
        writer._add_operation(
            CachedProduct, InsertOne({"name": "clash", "code": 1})
        )
        with pytest.raises(BulkWriteError):
            await writer.commit()
        found = sorted(
            d.name for d in await CachedProduct.find_all().to_list()
        )
        assert found == ["before", "new"]


@pytest.mark.replica_set
async def test_session_is_used_for_the_write() -> None:
    async with init(CatalogProduct) as database:
        await require_replica_set(database.client)
        async with database.client.start_session() as session:
            await session.start_transaction()
            writer = BulkWriter(session=session)
            writer._add_operation(
                CatalogProduct, InsertOne({"name": "rolled back", "code": 1})
            )
            result = await writer.commit()
            assert result.inserted_count == 1
            assert await CatalogProduct.find(session=session).count() == 1
            await session.abort_transaction()
        assert await CatalogProduct.count() == 0

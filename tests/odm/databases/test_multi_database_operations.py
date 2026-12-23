"""Multi-database operations, BulkWriter binding, caching, views, and model kinds.

Covers running the same models across multiple databases: CRUD operations,
queries, `BulkWriter` database binding and mismatch checks, task isolation,
links, unique indexes, views, cache isolation, inheritance, time series
collections, frames, and document copies.
"""

import asyncio
import copy
import datetime as dt
from typing import Annotated

import pytest
from pymongo import ReadPreference, WriteConcern
from pymongo.errors import DuplicateKeyError

from beanie import Document, View
from beanie.bulk import BulkWriter
from beanie.database import Database, add_database
from beanie.exceptions import (
    BeanieError,
    DatabaseMismatchError,
    InitError,
)
from beanie.fields import Indexed, Link
from beanie.settings import TimeSeriesConfig
from tests.support.database import (
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Brand(Document):
    name: str


class Stranger(Document):
    name: str


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: int = 0
    brand: Link[Brand] | None = None

    class Settings:
        use_cache = True


class ExpensiveProductsView(View):
    name: str
    price: int

    class Settings:
        source = Product
        pipeline = [{"$match": {"price": {"$gte": 100}}}]


class Animal(Document):
    name: Annotated[str, Indexed(unique=True)]

    class Settings:
        is_root = True


class Dog(Animal):
    friendly: bool = True


class SensorReading(Document):
    recorded_at: dt.datetime
    value: float

    class Settings:
        timeseries = TimeSeriesConfig(time_field="recorded_at")


@pytest.fixture
async def two():
    async with scratch_database("multi_first") as first:
        client = first.client
        second = client[unique_database_name("multi_second")]
        models = [Brand, Product, ExpensiveProductsView]
        await init_on(first, *models)
        await add_database(second, document_models=models)
        try:
            yield first, second
        finally:
            await client.drop_database(second.name)


@pytest.fixture
async def third(two):
    first, _ = two
    client = first.client
    database = client[unique_database_name("multi_third")]
    try:
        yield database
    finally:
        await client.drop_database(database.name)


@pytest.fixture
async def two_model_dbs():
    async with scratch_database("models_first") as first:
        client = first.client
        second = client[unique_database_name("models_sec")]
        await init_on(first, Animal, Dog, SensorReading)
        await add_database(
            second, document_models=[Animal, Dog, SensorReading]
        )
        try:
            yield first, second
        finally:
            await client.drop_database(second.name)


async def _product_names() -> list[str]:
    return sorted(item.name for item in await Product.find_all().to_list())


async def test_the_same_class_keeps_the_data_of_each_database_apart(two):
    first, second = two
    col = Product.beanie_model.collection_name
    await Product(name="in first").insert()
    async with Database(second):
        await Product(name="in second").insert()
        assert await _product_names() == ["in second"]
    assert await _product_names() == ["in first"]
    assert await first[col].count_documents({}) == 1
    assert await second[col].count_documents({}) == 1


async def test_every_kind_of_write_goes_to_the_block_database(two):
    first, second = two
    col = Product.beanie_model.collection_name
    async with Database(second):
        await Product.insert_many(
            [Product(name="alpha"), Product(name="beta")]
        )
        found = await Product.find_one(Product.name == "alpha")
        assert found is not None
        await found.set({Product.price: 5})
        await found.inc({Product.price: 1})
        await Product.find(Product.name == "beta").update(
            {"$set": {"price": 9}}
        )
        refetched = await Product.get(found.id)
        assert refetched is not None
        assert refetched.price == 6
        assert await Product.find(Product.price > 0).count() == 2
        total = await Product.sum(Product.price)
        assert total == 15
        await found.delete()
        await Product.find(Product.name == "beta").delete()
        assert await Product.find_all().count() == 0
    assert await first[col].count_documents({}) == 0


async def test_a_bulk_writer_remembers_the_database_it_was_made_in(two):
    first, second = two
    col = Product.beanie_model.collection_name
    async with Database(second):
        bulk = BulkWriter()
        await Product.insert_one(Product(name="bulk"), bulk_writer=bulk)
    await bulk.commit()
    assert await second[col].count_documents({}) == 1
    assert await first[col].count_documents({}) == 0


async def test_a_writer_made_outside_ignores_the_block_of_an_operation(two):
    first, second = two
    col = Product.beanie_model.collection_name
    bulk = BulkWriter()
    async with Database(second):
        await Product.insert_one(Product(name="bulk"), bulk_writer=bulk)
    await bulk.commit()
    assert await first[col].count_documents({}) == 1
    assert await second[col].count_documents({}) == 0


async def test_a_writer_made_in_a_block_takes_an_operation_from_outside(two):
    first, second = two
    col = Product.beanie_model.collection_name
    async with Database(second):
        bulk = BulkWriter()
    await Product.insert_one(Product(name="bulk"), bulk_writer=bulk)
    await bulk.commit()
    assert await second[col].count_documents({}) == 1
    assert await first[col].count_documents({}) == 0


async def test_a_writer_made_in_a_block_ignores_another_block_of_an_operation(
    two, third
):
    first, second = two
    col = Product.beanie_model.collection_name
    await add_database(
        third, document_models=[Brand, Product, ExpensiveProductsView]
    )
    async with Database(second):
        bulk = BulkWriter()
    async with Database(third):
        await Product.insert_one(Product(name="bulk"), bulk_writer=bulk)
    await bulk.commit()
    assert await second[col].count_documents({}) == 1
    assert await third[col].count_documents({}) == 0
    assert await first[col].count_documents({}) == 0


async def test_a_query_remembers_the_database_it_was_made_in(two):
    _, second = two
    async with Database(second):
        await Product(name="in second").insert()
        query = Product.find_all()
    assert [item.name for item in await query.to_list()] == ["in second"]
    assert await _product_names() == []


async def test_a_loaded_document_goes_back_to_its_database(two):
    first, second = two
    col = Product.beanie_model.collection_name
    async with Database(second):
        await Product(name="widget").insert()
        product = await Product.find_one(Product.name == "widget")
    assert product is not None
    product.price = 7
    await product.save()
    await product.set({Product.name: "renamed"})
    stored = await second[col].find_one({})
    assert stored is not None
    assert stored["name"] == "renamed"
    assert stored["price"] == 7
    assert await first[col].count_documents({}) == 0


async def test_a_new_document_takes_the_database_of_its_block(two):
    _, second = two
    col = Product.beanie_model.collection_name
    product = Product(name="new")
    async with Database(second):
        await product.insert()
    assert await second[col].count_documents({}) == 1
    product.price = 3
    await product.save()
    stored = await second[col].find_one({})
    assert stored is not None
    assert stored["price"] == 3


async def test_saving_in_a_block_of_another_database_is_refused(two):
    first, second = two
    async with Database(second):
        await Product(name="item").insert()
        product = await Product.find_one(Product.name == "item")
    assert product is not None
    with pytest.raises(DatabaseMismatchError) as raised:
        async with Database(first):
            await product.save()
    assert second.name in str(raised.value)
    assert first.name in str(raised.value)
    assert isinstance(raised.value, BeanieError)
    assert "Build a new document" in raised.value.beanie_hint


async def test_a_document_loaded_from_the_default_is_also_checked(two):
    first, second = two
    await Product(name="item").insert()
    async with Database(second):
        pass
    product = await Product.find_one(Product.name == "item")
    assert product is not None
    with pytest.raises(DatabaseMismatchError) as raised:
        async with Database(second):
            await product.save()
    assert first.name in str(raised.value)
    assert second.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint


async def test_blocks_nest_and_restore_the_outer_database(two):
    first, second = two
    async with Database(second):
        await Product(name="outer").insert()
        async with Database(first):
            await Product(name="inner").insert()
        assert await _product_names() == ["outer"]
    assert await _product_names() == ["inner"]


async def test_a_task_started_in_a_block_works_in_that_block(two):
    first, second = two
    col = Product.beanie_model.collection_name

    async def work() -> None:
        await Product(name="from a task").insert()

    async with Database(second):
        await asyncio.create_task(work())
    assert await second[col].count_documents({}) == 1
    assert await first[col].count_documents({}) == 0


async def test_two_tasks_at_once_do_not_mix_their_databases(two):
    first, second = two
    col = Product.beanie_model.collection_name

    async def work(database, prefix: str) -> None:
        async with Database(database):
            for idx in range(10):
                await Product(name=f"{prefix}{idx}").insert()
                await asyncio.sleep(0)

    await asyncio.gather(work(first, "first_"), work(second, "second_"))
    for database, prefix in ((first, "first_"), (second, "second_")):
        names = [doc["name"] async for doc in database[col].find({})]
        assert len(names) == 10
        assert all(name.startswith(prefix) for name in names)


async def test_links_are_followed_inside_the_block_database(two):
    first, second = two
    for database, brand_name in ((first, "one"), (second, "two")):
        async with Database(database):
            brand = await Brand(name=brand_name).insert()
            await Product(name="linked", brand=brand).insert()
    for database, brand_name in ((first, "one"), (second, "two")):
        async with Database(database):
            product = await Product.find_one(
                Product.name == "linked", fetch_links=True
            )
            assert product is not None
            assert isinstance(product.brand, Brand)
            assert product.brand.name == brand_name


async def test_add_database_makes_the_indexes_of_the_models(two):
    _, second = two
    async with Database(second):
        await Product(name="same").insert()
        with pytest.raises(DuplicateKeyError):
            await Product(name="same").insert()


async def test_add_database_does_not_change_the_default(two):
    first, second = two
    col = Product.beanie_model.collection_name
    await add_database(
        second, document_models=[Brand, Product, ExpensiveProductsView]
    )
    await Product(name="default").insert()
    assert await first[col].count_documents({}) == 1
    assert await second[col].count_documents({}) == 0


async def test_a_view_works_in_each_prepared_database(two):
    first, second = two
    for database in (first, second):
        async with Database(database):
            await Product(name=f"cheap {database.name}", price=1).insert()
            await Product(name=f"dear {database.name}", price=500).insert()
    for database in (first, second):
        async with Database(database):
            names = [
                view.name
                for view in await ExpensiveProductsView.find_all().to_list()
            ]
            assert names == [f"dear {database.name}"]


async def test_init_can_prepare_a_list_of_databases():
    async with scratch_database("list_first") as first:
        client = first.client
        second = client[unique_database_name("list_second")]
        third_db = client[unique_database_name("list_third")]
        try:
            await init_on(
                first,
                Brand,
                Product,
                ExpensiveProductsView,
                databases=[second, third_db],
            )
            for database in (second, third_db):
                async with Database(database):
                    await Product(name="unique-item").insert()
                    with pytest.raises(DuplicateKeyError):
                        await Product(name="unique-item").insert()
        finally:
            await client.drop_database(second.name)
            await client.drop_database(third_db.name)


async def test_the_cache_keeps_the_databases_apart(two):
    first, second = two
    col = Product.beanie_model.collection_name
    await Product(name="first").insert()
    async with Database(second):
        await Product(name="second").insert()
    assert await _product_names() == ["first"]
    async with Database(second):
        assert await _product_names() == ["second"]
        await Product(name="more").insert()
        assert await _product_names() == ["more", "second"]
    await first[col].insert_one({"name": "raw", "price": 0})
    assert await _product_names() == ["first"]
    await Product.clear_cache()
    assert await _product_names() == ["first", "raw"]


async def test_with_options_shares_cache_scope_with_base_database(two):
    first, _ = two
    opted = first.with_options(
        write_concern=WriteConcern(w=1),
        read_preference=ReadPreference.PRIMARY,
    )
    await Product(name="initial").insert()
    assert await _product_names() == ["initial"]
    async with Database(opted):
        await Product(name="via-opted").insert()
    assert await _product_names() == ["initial", "via-opted"]


def test_a_database_given_as_nothing_is_an_error():
    with pytest.raises(InitError) as raised:
        Database(None)
    assert "AsyncDatabase" in str(raised.value)
    assert "NoneType" in str(raised.value)
    assert "AsyncDatabase" in raised.value.beanie_hint


async def test_a_block_of_a_database_that_is_not_prepared_is_refused(
    two, third
):
    async with Database(third):
        with pytest.raises(DatabaseMismatchError, match="add_database") as r1:
            Product.find()
        assert third.name in str(r1.value)
        assert "add_database" in r1.value.beanie_hint
        with pytest.raises(DatabaseMismatchError, match="add_database") as r2:
            await Product(name="unprepared").insert()
        assert third.name in str(r2.value)
        assert "add_database" in r2.value.beanie_hint
        with pytest.raises(DatabaseMismatchError, match="add_database") as r3:
            await Product.find_all().to_list()
        assert third.name in str(r3.value)
        assert "add_database" in r3.value.beanie_hint


async def test_a_database_prepared_later_is_accepted(two, third):
    await add_database(
        third, document_models=[Brand, Product, ExpensiveProductsView]
    )
    async with Database(third):
        await Product(name="in third").insert()
        assert await _product_names() == ["in third"]


async def test_init_takes_databases_in_the_list_of_the_class(two, third):
    first, _ = two
    await init_on(
        first,
        Brand,
        Product,
        ExpensiveProductsView,
        databases=[third],
    )
    async with Database(third):
        await Product(name="in third").insert()
        assert await _product_names() == ["in third"]


async def test_a_second_init_keeps_the_earlier_databases_known(two):
    first, second = two
    await init_on(first, Brand, Product, ExpensiveProductsView)
    async with Database(second):
        assert await Product.find_all().to_list() == []


async def test_a_writer_made_in_a_block_that_is_not_prepared_is_refused(
    two, third
):
    async with Database(third):
        writer = BulkWriter()
    with pytest.raises(DatabaseMismatchError, match="add_database") as raised:
        await Product.insert_one(Product(name="blocked"), bulk_writer=writer)
    assert third.name in str(raised.value)
    assert "add_database" in raised.value.beanie_hint
    assert len(writer.operations) == 0


async def test_a_writer_refuses_a_loaded_document_of_another_database(two):
    _, second = two
    async with Database(second):
        await Product(name="in second").insert()
        loaded = await Product.find_one(Product.name == "in second")
    writer = BulkWriter()
    assert loaded is not None
    with pytest.raises(
        DatabaseMismatchError, match="BulkWriter belongs"
    ) as raised:
        await Product.insert_one(loaded, bulk_writer=writer)
    assert "one BulkWriter for each database" in raised.value.beanie_hint
    assert len(writer.operations) == 0


async def test_a_writer_refuses_a_query_of_another_database(two):
    _, second = two
    await Product(name="in first").insert()
    async with Database(second):
        query = Product.find(Product.name == "in first")
    writer = BulkWriter()
    await Product.insert_one(Product(name="queued"), bulk_writer=writer)
    with pytest.raises(
        DatabaseMismatchError, match="BulkWriter belongs"
    ) as raised:
        await query.update({"$set": {"price": 1}}, bulk_writer=writer)
    assert "one BulkWriter for each database" in raised.value.beanie_hint
    assert len(writer.operations) == 1


async def test_a_new_document_takes_the_database_of_the_writer(two):
    first, second = two
    col = Product.beanie_model.collection_name
    async with Database(second):
        writer = BulkWriter()
    product = Product(name="new")
    await Product.insert_one(product, bulk_writer=writer)
    await writer.commit()
    assert await second[col].count_documents({}) == 1
    assert await first[col].count_documents({}) == 0
    async with Database(second):
        product.price = 5
        await product.save()
    stored = await second[col].find_one({})
    assert stored is not None
    assert stored["price"] == 5


async def test_a_writer_made_outside_refuses_a_class_of_another_database(
    two, third
):
    await init_on(third, Stranger)
    writer = BulkWriter()
    await Product.insert_one(Product(name="in first"), bulk_writer=writer)
    with pytest.raises(DatabaseMismatchError, match="add_database") as raised:
        await Stranger.insert_one(Stranger(name="foreign"), bulk_writer=writer)
    assert "Stranger" in str(raised.value)
    assert "add_database" in raised.value.beanie_hint


# ---------------------- inheritance, time series, frames, and document copies


async def test_inheritance_works_in_a_prepared_database(two_model_dbs):
    _, second = two_model_dbs
    col = Animal.beanie_model.collection_name
    async with Database(second):
        await Dog(name="rex").insert()
        await Animal(name="cat").insert()
        assert sorted(
            item.name
            for item in await Animal.find_all(with_children=True).to_list()
        ) == ["cat", "rex"]
        assert [dog.name for dog in await Dog.find_all().to_list()] == ["rex"]
    assert await Animal.find_all().to_list() == []
    stored = await second[col].find_one({"name": "rex"})
    assert stored is not None
    assert stored["_class_id"] == "Animal.Dog"


async def test_a_time_series_collection_is_made_in_a_prepared_database(
    two_model_dbs,
):
    _, second = two_model_dbs
    col = SensorReading.beanie_model.collection_name
    info = await second.command(
        {"listCollections": 1, "filter": {"name": col}}
    )
    options = info["cursor"]["firstBatch"][0]
    assert options["type"] == "timeseries"
    async with Database(second):
        await SensorReading(
            recorded_at=dt.datetime(2025, 1, 1), value=1.5
        ).insert()
        assert len(await SensorReading.find_all().to_list()) == 1
    assert await SensorReading.find_all().to_list() == []


async def test_a_frame_remembers_the_database_it_was_made_in(two_model_dbs):
    _, second = two_model_dbs
    async with Database(second):
        await Dog(name="rex").insert()
        frame = Dog.find_all().frame()
    assert len(await frame.to_list()) == 1


async def test_a_copy_of_a_document_keeps_its_database(two_model_dbs):
    _, second = two_model_dbs
    col = Animal.beanie_model.collection_name
    async with Database(second):
        await Dog(name="rex").insert()
        dog = await Dog.find_one(Dog.name == "rex")
    assert dog is not None
    for duplicate in (copy.deepcopy(dog), dog.model_copy(deep=True)):
        duplicate.friendly = False
        await duplicate.save()
    stored = await second[col].find_one({"name": "rex"})
    assert stored is not None
    assert stored["friendly"] is False


async def test_delete_and_set_are_checked_too(two_model_dbs):
    first, second = two_model_dbs
    col = Animal.beanie_model.collection_name
    async with Database(second):
        await Dog(name="rex").insert()
        dog = await Dog.find_one(Dog.name == "rex")
    assert dog is not None
    async with Database(first):
        with pytest.raises(DatabaseMismatchError) as del_raised:
            await dog.delete()
        assert second.name in str(del_raised.value)
        assert first.name in str(del_raised.value)
        assert "Build a new document" in del_raised.value.beanie_hint
        with pytest.raises(DatabaseMismatchError) as set_raised:
            await dog.set({Dog.friendly: False})
        assert second.name in str(set_raised.value)
        assert first.name in str(set_raised.value)
        assert "Build a new document" in set_raised.value.beanie_hint
    await dog.delete()
    assert await second[col].count_documents({}) == 0


async def test_calls_outside_a_block_go_to_the_default_database(two_model_dbs):
    first, second = two_model_dbs
    col = Animal.beanie_model.collection_name
    await Dog.insert_many([Dog(name="first_dog")])
    assert await first[col].count_documents({}) == 1
    assert await second[col].count_documents({}) == 0
    assert len(await Dog.find_all().to_list()) == 1
    async with Database(second):
        await Dog.insert_many([Dog(name="second_dog")])
        assert [dog.name for dog in await Dog.find_all().to_list()] == [
            "second_dog"
        ]


async def test_a_default_database_document_is_checked_after_the_first_block(
    two_model_dbs,
):
    first, second = two_model_dbs
    await Dog(name="rex").insert()
    dog = await Dog.find_one(Dog.name == "rex")
    assert dog is not None
    async with Database(second):
        with pytest.raises(DatabaseMismatchError) as raised:
            await dog.save()
    assert first.name in str(raised.value)
    assert second.name in str(raised.value)
    assert "Build a new document" in raised.value.beanie_hint


async def test_two_loads_of_one_document_are_equal(two_model_dbs):
    _, second = two_model_dbs
    async with Database(second):
        await Dog(name="rex").insert()
        first_load = await Dog.find_one(Dog.name == "rex")
        second_load = await Dog.find_one(Dog.name == "rex")
    assert first_load == second_load

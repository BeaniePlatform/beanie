"""`find_one(...).update(...)` (docs/odm/update.md, "Change one document"):
the first match changes, nothing runs before the await, the soft delete scope,
the result and the session of the update."""

import pytest
from pymongo.results import UpdateResult

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import UpdateError
from beanie.operators import Inc, Set
from beanie.queries import UpdateResponse
from tests.support.database import init
from tests.support.discard import discard

pytestmark = pytest.mark.feature


class Product(Document):
    name: str = ""
    price: int = 0
    stock: int = 0


class SoftProduct(Document):
    name: str = ""
    price: int = 0

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Product, SoftProduct) as database:
        yield database


async def prices(model=Product):
    rows = model.get_pymongo_collection().find({}).sort("_id")
    return [(row["name"], row["price"]) async for row in rows]


async def two_milka(model=Product):
    first = await model(name="Milka", price=1).insert()
    second = await model(name="Milka", price=1).insert()
    return first, second


async def test_the_result_is_an_update_query_and_nothing_runs_yet(database):
    await two_milka()
    query = Product.find_one(Product.name == "Milka").update(
        Set({Product.price: 4})
    )
    assert await prices() == [("Milka", 1), ("Milka", 1)]
    await query
    assert sorted(await prices()) == [("Milka", 1), ("Milka", 4)]


async def test_only_the_first_matching_document_changes(database):
    first, _ = await two_milka()
    await Product.find_one(Product.name == "Milka").update(
        Set({Product.price: 4})
    )
    changed = await Product.get_pymongo_collection().find_one(
        {"_id": first.id}
    )
    assert changed["price"] == 4
    assert (
        await Product.get_pymongo_collection().count_documents({"price": 4})
        == 1
    )


async def test_a_deleted_document_of_a_soft_delete_class_is_not_touched(
    database,
):
    first, second = await two_milka(SoftProduct)
    await first.delete()
    await SoftProduct.find_one(SoftProduct.name == "Milka").update(
        Set({SoftProduct.price: 4})
    )
    collection = SoftProduct.get_pymongo_collection()
    rows = {row["_id"]: row["price"] async for row in collection.find({})}
    assert rows[first.id] == 1
    assert rows[second.id] == 4


async def test_with_deleted_the_deleted_document_can_be_changed(database):
    first, _ = await two_milka(SoftProduct)
    await first.delete()
    await SoftProduct.find_one(
        SoftProduct.name == "Milka", with_deleted=True
    ).update(Set({SoftProduct.price: 9}))
    row = await SoftProduct.get_pymongo_collection().find_one(
        {"_id": first.id}
    )
    assert row["price"] == 9


async def test_later_changes_of_the_find_query_do_not_change_the_update(
    database,
):
    await Product(name="Milka", price=1).insert()
    await Product(name="Other", price=1).insert()
    find = Product.find_one(Product.name == "Milka")
    update = find.update(Set({Product.price: 5}))
    find = find.find_one(Product.name == "Other")
    await update
    assert sorted(await prices()) == [("Milka", 5), ("Other", 1)]


async def test_modifications_are_applied_in_the_order_passed(database):
    await Product(name="Milka", price=1, stock=1).insert()
    await Product.find_one(Product.name == "Milka").update(
        Set({Product.price: 10}), Inc({Product.stock: 2})
    )
    row = await Product.get_pymongo_collection().find_one({"name": "Milka"})
    assert (row["price"], row["stock"]) == (10, 3)


async def test_plain_mappings_and_pipeline_lists_are_accepted(database):
    await Product(name="Milka", price=1).insert()
    await Product.find_one(Product.name == "Milka").update(
        {"$set": {"price": 2}}
    )
    await Product.find_one(Product.name == "Milka").update(
        [{"$set": {"price": {"$add": ["$price", 5]}}}]
    )
    assert await prices() == [("Milka", 7)]


async def test_default_result_is_the_driver_result(database):
    await Product(name="Milka", price=1).insert()
    result = await Product.find_one(Product.name == "Milka").update(
        Set({Product.price: 2})
    )
    assert isinstance(result.raw, UpdateResult)
    assert result.modified_count == 1


async def test_response_type_gives_the_updated_document(database):
    await Product(name="Milka", price=1).insert()
    result = await Product.find_one(Product.name == "Milka").update(
        Set({Product.price: 2}),
        response_type=UpdateResponse.NEW_DOCUMENT,
    )
    assert isinstance(result, Product)
    assert result.price == 2


async def test_driver_arguments_are_passed(database):
    await Product.find_one(Product.name == "Nobody").update(
        Set({Product.price: 3}), upsert=True
    )
    assert await prices() == [("Nobody", 3)]


async def test_with_a_bulk_writer_the_operation_is_queued(database):
    await Product(name="Milka", price=1).insert()
    writer = BulkWriter()
    await Product.find_one(Product.name == "Milka").update(
        Set({Product.price: 8}), bulk_writer=writer
    )
    assert len(writer.operations) == 1
    assert await prices() == [("Milka", 1)]
    await writer.commit()
    assert await prices() == [("Milka", 8)]


async def test_session_passed_to_an_update_is_not_given_to_the_find_query(
    database,
):
    await Product(name="Milka", price=1).insert()
    find = Product.find_one(Product.name == "Milka")
    async with database.client.start_session() as session:
        update = discard(find.update(Set({Product.price: 2}), session=session))
        assert update.session is session
        assert find.session is None


async def test_without_a_session_the_one_of_the_find_query_is_used(database):
    find = Product.find_one(Product.name == "Milka")
    assert discard(find.update(Set({Product.price: 2}))).session is None
    async with database.client.start_session() as session:
        find = find.set_session(session)
        assert discard(find.update(Set({Product.price: 2}))).session is session


async def test_a_wrong_modification_fails_at_the_call_of_update(database):
    await Product(name="Milka", price=1).insert()
    with pytest.raises(UpdateError):
        Product.find_one(Product.name == "Milka").update(5)

"""`save()` writes the whole document and returns the same object: a new
document is inserted, a stored one gets every declared field, a document whose
id is in no row is inserted under that id."""

from typing import Annotated

import pytest
from pymongo import monitoring
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str = ""
    price: float = 0.0
    stock: int = 0
    tags: list[str] = []


class Voucher(Document):
    code: Annotated[str, Indexed(unique=True)]
    note: str = ""


class Ledger(Document):
    name: str = ""

    class Settings:
        use_revision = True


class CommentLog(monitoring.CommandListener):
    """The comments of the write commands that go to the database of the
    running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.comments: list[object] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in (
            "update",
            "findAndModify",
        ):
            self.comments.append(event.command.get("comment"))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = CommentLog()
monitoring.register(recorder)


@pytest.fixture
async def database():
    async with init(Product, Voucher, Ledger) as database:
        recorder.database = database.name
        recorder.comments.clear()
        yield database


async def rows(model):
    return await model.get_pymongo_collection().find({}).to_list()


async def test_a_new_document_is_inserted_and_gets_its_id(database):
    product = Product(name="a", price=1.5)

    result = await product.save()

    assert result is product
    assert product.id is not None
    stored = await rows(Product)
    assert len(stored) == 1
    assert stored[0]["_id"] == product.id
    assert stored[0]["name"] == "a"
    assert stored[0]["price"] == pytest.approx(1.5)


async def test_a_stored_document_gets_all_fields_written(database):
    product = await Product(name="a", price=1, stock=3, tags=["x"]).insert()
    await Product.get_pymongo_collection().update_one(
        {"_id": product.id}, {"$set": {"stock": 99, "tags": ["other"]}}
    )
    product.price = 2

    await product.save()

    stored = await rows(Product)
    assert len(stored) == 1
    assert stored[0]["price"] == 2
    assert stored[0]["stock"] == 3
    assert stored[0]["tags"] == ["x"]


async def test_saving_twice_keeps_one_row_with_the_new_value(database):
    product = Product(name="a", price=1)
    await product.save()
    product.price = 7

    await product.save()

    stored = await rows(Product)
    assert len(stored) == 1
    assert stored[0]["price"] == 7


async def test_a_row_deleted_by_another_program_is_written_again(database):
    product = await Product(name="a").insert()
    await Product.get_pymongo_collection().delete_many({})
    product.name = "back"

    await product.save()

    stored = await rows(Product)
    assert [row["name"] for row in stored] == ["back"]
    assert stored[0]["_id"] == product.id


async def test_save_never_raises_document_not_found(database):
    ledger = await Ledger(name="a").insert()
    await Ledger.get_pymongo_collection().delete_many({})

    await ledger.save()

    assert len(await rows(Ledger)) == 1
    gone = await Product(name="x").insert()
    await Product.get_pymongo_collection().delete_many({})
    with pytest.raises(DocumentNotFoundError):
        await gone.update({"$set": {"name": "y"}})


async def test_save_returns_the_document(database):
    stored = await Product(name="a").insert()
    stored.price = 5

    result = await stored.save()
    fresh = Product(name="b")
    new_result = await fresh.save()

    assert result is stored
    assert new_result is fresh


async def test_save_of_a_copy_replaces_the_stored_document(database):
    product = await Product(name="a", price=1).insert()
    changed = product.model_copy(update={"price": 42})

    await changed.save()

    stored = await Product.get(product.id)
    assert stored.price == 42
    assert product.price == 1


async def test_save_inserts_a_document_that_was_never_stored(database):
    product = Product(name="a", tags=["x"])

    saved = await product.save()

    assert saved.id is not None
    stored = await Product.get(saved.id)
    assert stored == product


async def test_a_unique_index_error_is_the_drivers_own(database):
    await Voucher(code="x").insert()
    other = Voucher(code="x")

    with pytest.raises(DuplicateKeyError):
        await other.save()


async def test_driver_arguments_go_on_to_the_update(database):
    await Product(name="a").save(comment="from-save")

    assert "from-save" in recorder.comments

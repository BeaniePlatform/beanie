"""`Model.replace_many(documents)`: every given stored document is replaced by
its current values in one bulk write, and what it refuses before it writes."""

import pytest
from bson import ObjectId
from pydantic import ValidationError
from pymongo import monitoring

from beanie import Document
from beanie.actions import Replace, before_event
from beanie.exceptions import QueryError, ReplaceError
from tests.support.database import init, require_server_version

pytestmark = pytest.mark.feature


class Product(Document):
    name: str = ""
    price: int = 0

    class Settings:
        is_root = True


class Part(Product):
    extra: int = 0


class Crate(Document):
    label: str = ""


class CommandLog(monitoring.CommandListener):
    """The commands that go to the database of the running test. A bulk
    write goes to the admin database and names its collections."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.names: list[str] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "bulkWrite":
            spaces = event.command["nsInfo"]
            if any(
                item["ns"].startswith(f"{self.database}.") for item in spaces
            ):
                self.names.append("bulkWrite")
        elif event.database_name == self.database:
            self.names.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = CommandLog()
monitoring.register(recorder)


@pytest.fixture
async def database():
    async with init(Product, Part, Crate) as database:
        recorder.database = database.name
        recorder.names.clear()
        yield database


async def make(model=Product, n=3):
    documents = [model(name=f"n{i}", price=i) for i in range(n)]
    for document in documents:
        await document.insert()
    return documents


async def prices(model=Product):
    rows = await model.get_pymongo_collection().find().to_list()
    return sorted(row["price"] for row in rows)


async def test_replace_many_replaces_the_given_documents(database):
    created = await make(n=10)
    to_replace = created[:5]
    for document in to_replace:
        document.name = "REPLACED_VALUE"

    await Product.replace_many(to_replace)

    replaced = await Product.find_many({"name": "REPLACED_VALUE"}).to_list()
    assert len(replaced) == 5


async def test_all_are_replaced(database):
    products = await make()
    for product in products:
        product.price += 100

    assert await Product.replace_many(products) is None

    assert await prices() == [100, 101, 102]


async def test_it_is_one_write(database):
    await require_server_version(database.client, (8, 0))
    products = await make()
    recorder.names.clear()

    await Product.replace_many(products)

    assert recorder.names.count("bulkWrite") == 1
    assert "update" not in recorder.names


async def test_empty_list(database):
    with pytest.raises(QueryError, match="at least one"):
        await Product.replace_many([])


async def test_replace_many_takes_a_session(database):
    products = await make()
    async with database.client.start_session() as session:
        products[0].price = 77
        await Product.replace_many(products, session=session)

    assert await Product.get(products[0].id) is not None
    assert (await Product.get(products[0].id)).price == 77


async def test_a_missing_document_replaces_nothing_in_the_given_list(
    database,
):
    created = await make(n=10)
    to_replace = created[:5]
    created[0].id = ObjectId()
    for document in to_replace:
        document.name = "REPLACED_VALUE"

    with pytest.raises(ReplaceError):
        await Product.replace_many(to_replace)


async def test_a_missing_document_replaces_nothing(database):
    products = await make()
    for product in products:
        product.price = 500
    never = Product(id=ObjectId(), name="never", price=500)

    with pytest.raises(ReplaceError):
        await Product.replace_many([*products, never])

    assert await prices() == [0, 1, 2]


async def test_a_document_without_an_id(database):
    products = await make()

    with pytest.raises(ReplaceError):
        await Product.replace_many([*products, Product(name="no id")])


@pytest.mark.parametrize("bad", [None, {"name": "x"}, "text"])
async def test_a_wrong_element_names_position_and_class(database, bad):
    products = await make(n=2)

    with pytest.raises(QueryError) as raised:
        await Product.replace_many([products[0], bad, products[1]])

    text = str(raised.value)
    assert "1" in text
    assert "Product" in text


async def test_unrelated_and_parent_instances(database):
    products = await make(n=1)
    with pytest.raises(QueryError):
        await Product.replace_many([products[0], Crate(label="o")])
    part = Part(name="c")
    await part.insert()
    with pytest.raises(QueryError):
        await Part.replace_many([Product(name="r", id=part.id)])


async def test_a_subclass_instance_is_accepted(database):
    part = Part(name="c", extra=1)
    await part.insert()
    part.extra = 9

    await Product.replace_many([part])

    stored = await Part.get_pymongo_collection().find_one({"_id": part.id})
    assert stored["extra"] == 9


async def test_the_same_object_twice(database):
    products = await make(n=2)
    products[0].price = 999

    with pytest.raises(ReplaceError) as raised:
        await Product.replace_many([products[0], products[1], products[0]])

    assert str(products[0].id) in str(raised.value)
    stored = await Product.get_pymongo_collection().find_one(
        {"_id": products[0].id}
    )
    assert stored["price"] == 0


async def test_two_objects_with_one_id_in_two_forms(database):
    products = await make(n=1)
    twin = Product(**{"id": str(products[0].id), "name": "twin"})
    products[0].price = 5

    with pytest.raises(ReplaceError):
        await Product.replace_many([products[0], twin])

    stored = await Product.get_pymongo_collection().find_one(
        {"_id": products[0].id}
    )
    assert stored["price"] == 0


async def test_a_repeat_is_found_without_asking_the_database(database):
    products = await make(n=1)
    recorder.names.clear()

    with pytest.raises(ReplaceError):
        await Product.replace_many([products[0], products[0]])

    assert recorder.names == []


async def test_replace_many_validates_all_before_any_before_replace_hook():
    seen: list[str] = []

    class GuardedProduct(Document):
        name: str = ""
        price: int = 0

        class Settings:
            validate_on_save = True

        @before_event(Replace)
        def record_before_replace(self) -> None:
            seen.append(self.name)

    async with init(GuardedProduct):
        first = await GuardedProduct(name="first", price=1).insert()
        second = await GuardedProduct(name="second", price=2).insert()
        first.price = 10
        second.__dict__["price"] = "not-an-int"

        with pytest.raises(ValidationError):
            await GuardedProduct.replace_many([first, second])

        assert seen == []
        stored_first = await GuardedProduct.get(first.id)
        assert stored_first is not None
        assert stored_first.price == 1

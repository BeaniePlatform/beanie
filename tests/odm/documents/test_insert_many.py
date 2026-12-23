"""`Model.insert_many(documents)`: one request, a result with the ids in list
order, any iterable, what it refuses and what the server refuses."""

from typing import Annotated

import pytest
from pymongo import monitoring
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.exceptions import BeanieError, ExternalError, QueryError
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str = ""

    class Settings:
        is_root = True


class SpecialItem(Item):
    extra: str = ""


class Other(Document):
    number: int = 0


class Parcel(Document):
    name: str = ""
    code: Annotated[int, Indexed(unique=True)]


class InsertLog(monitoring.CommandListener):
    """The insert commands that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.sizes: list[int] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "insert"
        ):
            self.sizes.append(len(event.command["documents"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


recorder = InsertLog()
monitoring.register(recorder)


@pytest.fixture
async def database():
    async with init(Item, SpecialItem, Other, Parcel) as database:
        recorder.database = database.name
        recorder.sizes.clear()
        yield database


async def names(model):
    return [document.name for document in await model.find_all().to_list()]


async def test_insert_many_writes_every_document(database):
    documents = [Item(name=str(number)) for number in range(10)]

    await Item.insert_many(documents)

    assert len(await Item.find_all().to_list()) == 10


async def test_all_documents_are_written_in_the_given_order(database):
    items = [Item(name=name) for name in ("a", "b", "c")]

    result = await Item.insert_many(items)

    assert len(result.inserted_ids) == 3
    assert await names(Item) == ["a", "b", "c"]


async def test_the_write_is_one_request(database):
    await Item.insert_many([Item(name=str(number)) for number in range(5)])

    assert recorder.sizes == [5]


async def test_a_generator_is_accepted(database):
    result = await Item.insert_many(Item(name=str(n)) for n in range(4))

    assert len(result.inserted_ids) == 4
    assert await names(Item) == ["0", "1", "2", "3"]


async def test_a_subclass_instance_is_accepted(database):
    await Item.insert_many([Item(name="p"), SpecialItem(name="s")])

    rows = await Item.get_pymongo_collection().find({}).to_list()
    assert [row["name"] for row in rows] == ["p", "s"]


async def test_the_driver_error_is_wrapped(database):
    with pytest.raises(BulkWriteError) as caught:
        await Parcel.insert_many(
            [Parcel(name="a", code=1), Parcel(name="b", code=1)]
        )

    error = caught.value
    assert isinstance(error, BeanieError)
    assert isinstance(error, ExternalError)
    assert type(error) is not BulkWriteError
    assert isinstance(error.__cause__, BulkWriteError)


@pytest.mark.parametrize(
    "bad, type_name",
    [
        (None, "NoneType"),
        ({"name": "dict"}, "dict"),
        (Other(number=1), "Other"),
    ],
    ids=["none", "dict", "unrelated"],
)
async def test_an_element_that_is_no_instance_is_refused(
    database, bad, type_name
):
    # docs/odm/insert.md quotes this text
    items = [Item(name="ok"), bad, Item(name="after")]

    with pytest.raises(QueryError) as caught:
        await Item.insert_many(items)

    assert str(caught.value) == (
        f"element 1 of the documents is {type_name}, expected Item"
    )
    assert await Item.count() == 0


async def test_an_instance_of_a_parent_class_is_refused(database):
    with pytest.raises(QueryError) as caught:
        await SpecialItem.insert_many([SpecialItem(name="s"), Item(name="p")])

    # docs/odm/insert.md quotes this text
    assert str(caught.value) == (
        "element 1 of the documents is Item, expected SpecialItem"
    )
    assert await Item.count() == 0


@pytest.mark.parametrize("empty", [[], iter(())], ids=["list", "iterator"])
async def test_nothing_to_insert_is_an_error(database, empty):
    with pytest.raises(QueryError) as caught:
        await Item.insert_many(empty)

    assert isinstance(caught.value, BeanieError)
    # docs/odm/insert.md quotes this text
    assert str(caught.value) == "insert_many needs at least one document"
    assert await Item.count() == 0

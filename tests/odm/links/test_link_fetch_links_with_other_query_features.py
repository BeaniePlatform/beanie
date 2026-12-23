"""`fetch_links=True` works together with the other query features: a
projection to a model, a chained `aggregate`, text search (the `$text` filter
stays first in the pipeline), a chained `delete` and a chained `update`."""

import pymongo
import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import BeanieObjectId, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Region(Document):
    state: str | None = "TEST"
    city: str | None = "TEST"
    district: str | None = "TEST"


class Address(Document):
    region: Link[Region] | None = None
    phone_number: str | None = None
    street: str | None = None


class AddressView(BaseModel):
    id: BeanieObjectId | None = Field(alias="_id", default=None)
    phone_number: str | None = None
    street: str | None = None
    state: str | None = None
    city: str | None = None
    district: str | None = None

    class Settings:
        projection = {
            "id": "$_id",
            "phone_number": 1,
            "street": 1,
            "sub_district": "$region.sub_district",
            "city": "$region.city",
            "state": "$region.state",
        }


class Shelf(Document):
    number: int


class Note(Document):
    text: str
    shelf: Link[Shelf]

    class Settings:
        indexes = [
            pymongo.IndexModel(
                [("text", pymongo.TEXT)],
                name="text_index",
            )
        ]


class Lock(Document):
    key: int


class Window(Document):
    width: int
    height: int
    lock: Link[Lock] | None = None


class Door(Document):
    thickness: int = 10
    window: Link[Window] | None = None
    locks: list[Link[Lock]] | None = None


class House(Document):
    windows: list[Link[Window]]
    door: Link[Door]
    height: int = 2
    name: str


@pytest.fixture
async def address_database():
    async with init(Region, Address) as database:
        yield database


@pytest.fixture
async def note_database():
    async with init(Shelf, Note, skip_search_indexes=True) as database:
        yield database


@pytest.fixture
async def house_database():
    async with init(Lock, Window, Door, House) as database:
        yield database


async def test_with_projection(address_database):
    await Address(region=Region()).insert(link_rule=WriteRules.WRITE)
    res = await Address.find_one(fetch_links=True).project(AddressView)
    assert res.id is not None
    assert res.state == "TEST"
    assert res.city == "TEST"


async def test_with_chaining_aggregation(address_database):
    region = Region()
    await region.insert()

    for _ in range(10):
        await Address(region=region).insert()

    second_region = Region()
    await second_region.insert()

    for _ in range(10):
        await Address(region=second_region).insert()

    addresses_count = (
        await Address.find(Address.region.id == region.id, fetch_links=True)
        .aggregate([{"$count": "count"}])
        .to_list()
    )

    assert addresses_count[0] == {"count": 10}


async def test_text_search(note_database):
    first = Note(text="hello world", shelf=Shelf(number=1))
    await first.insert(link_rule=WriteRules.WRITE)

    second = Note(text="hi world", shelf=Shelf(number=2))
    await second.insert(link_rule=WriteRules.WRITE)

    docs = await Note.find(
        {"$text": {"$search": "hello"}}, fetch_links=True
    ).to_list()
    assert len(docs) == 1


async def test_count_and_aggregate_with_text_and_link_filters(note_database):
    first = Shelf(number=1)
    second = Shelf(number=2)
    await first.insert()
    await second.insert()

    # Only the documents with the word "apple" that point at `first` must be
    # found: 5 of them. The others differ in the word or the link.
    for target in (first, second):
        await Note.insert_many(
            [Note(text="apple", shelf=target) for _ in range(5)]
            + [Note(text="pear", shelf=target) for _ in range(2)]
        )

    apples_of_first = Note.find(
        {"$text": {"$search": "apple"}},
        Note.shelf.number == 1,
        fetch_links=True,
    )

    # A $text filter must stay first in the pipeline for both calls.
    assert await apples_of_first.count() == 5
    counted_by_pipeline = await apples_of_first.aggregate(
        [{"$count": "count"}]
    ).to_list()
    assert counted_by_pipeline == [{"count": 5}]


async def shared_houses(heights):
    shared_lock = await Lock(key=123).insert()
    shared_window = await Window(width=1, height=2, lock=shared_lock).insert()
    shared_door = await Door(
        thickness=10, window=shared_window, locks=[shared_lock]
    ).insert()
    for height in heights:
        await House(
            windows=[shared_window],
            door=shared_door,
            height=height,
            name=f"house-{height}",
        ).insert()


async def test_delete_after_fetching_links(house_database):
    house_heights = (10, 12)
    await shared_houses(house_heights)

    # A .find(fetch_links=True) query must still be usable as the target of
    # .delete(): resolving the linked-document filter should not get in the
    # way of the delete itself running.
    delete_result = await House.find(
        House.height > 5, fetch_links=True
    ).delete()
    assert delete_result.deleted_count == len(house_heights)

    assert await House.find_all().count() == 0


async def test_update_after_a_chained_find_that_fetches_links(house_database):
    await shared_houses((10, 15))

    # fetch_links=True set on the first .find() must survive being chained
    # through a second .find(), and the combined query must still accept
    # .update() afterward.
    update_result = await (
        House.find(House.height > 5, fetch_links=True)
        .find(House.height <= 19)
        .update({"$set": {"name": "renamed"}})
    )
    assert update_result.modified_count == 2

    renamed_count = await House.find(House.name == "renamed").count()
    assert renamed_count == 2

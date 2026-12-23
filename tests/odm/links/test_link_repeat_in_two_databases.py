"""A target met twice is a repeat only when the class, the database and the id
are the same: the same id and class in two databases are two documents, each
read from its own database."""

import pytest

from beanie import Document
from beanie.database import Database, add_database
from beanie.fields import Link
from tests.support.database import init, unique_database_name

pytestmark = pytest.mark.feature


class Tag(Document):
    name: str


class Item(Document):
    name: str
    tag: Link[Tag]


@pytest.fixture
async def two():
    async with init(Tag, Item) as first:
        second = first.client[unique_database_name("second")]
        await add_database(second, document_models=[Tag, Item])
        try:
            yield second
        finally:
            await first.client.drop_database(second.name)


async def test_the_same_id_in_two_databases_is_not_a_repeat(two):
    tag = await Tag(name="tag of first").insert()
    await Item(name="item", tag=tag).insert()
    from_first = await Item.find_one(Item.name == "item")
    async with Database(two):
        await Tag(id=tag.id, name="tag of second").insert()
        await Item(name="item", tag=tag).insert()
        from_second = await Item.find_one(Item.name == "item")
    assert from_first.tag.ref.id == from_second.tag.ref.id
    found = await Link.fetch_many([from_first.tag, from_second.tag])
    assert [item.name for item in found] == ["tag of first", "tag of second"]
    again = await Link.fetch_many(
        [from_first.tag, from_second.tag, from_first.tag]
    )
    assert [item.name for item in again] == [
        "tag of first",
        "tag of second",
        "tag of first",
    ]
    assert again[0] == again[2]
    assert again[0] is not again[2]

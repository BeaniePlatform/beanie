"""A link read from a document that was loaded from another database reads
THAT database, also outside the use_database block."""

import copy
import pickle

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
    tag: Link[Tag] | None = None
    tags: list[Link[Tag]] = []


@pytest.fixture
async def two():
    async with init(Tag, Item) as first:
        second = first.client[unique_database_name("second")]
        await add_database(second, document_models=[Tag, Item])
        try:
            yield first.database, second
        finally:
            await first.client.drop_database(second.name)


@pytest.fixture
async def loaded_from_second(two):
    """An Item of the second database, loaded inside the block, used
    outside it. The first database holds a Tag with another name under
    the same id, so a read of the wrong database cannot pass."""
    _, second = two
    async with Database(second):
        tag = Tag(name="tag of second")
        await tag.insert()
        extra = Tag(name="second extra")
        await extra.insert()
        await Item(name="item", tag=tag, tags=[tag, extra]).insert()
        item = await Item.find_one(Item.name == "item")
    assert item is not None
    await Tag(id=tag.id, name="tag of first").insert()
    return item


async def test_fetch_all_links_outside_the_block_reads_the_database_of_the_document(
    loaded_from_second,
):
    item = loaded_from_second
    await item.fetch_all_links()
    assert item.tag.name == "tag of second"
    assert [t.name for t in item.tags] == ["tag of second", "second extra"]


async def test_fetch_link_outside_the_block_reads_the_database_of_the_document(
    loaded_from_second,
):
    item = loaded_from_second
    await item.fetch_link("tag")
    assert item.tag.name == "tag of second"


async def test_link_fetch_outside_the_block_reads_the_database_of_the_document(
    loaded_from_second,
):
    found = await loaded_from_second.tag.fetch()
    assert isinstance(found, Tag)
    assert found.name == "tag of second"


async def test_a_list_of_links_fetch_list_reads_the_database_of_the_document(
    loaded_from_second,
):
    found = await Link.fetch_list(loaded_from_second.tags)
    assert [t.name for t in found] == ["tag of second", "second extra"]


async def test_a_fetched_target_is_a_document_of_the_same_database(
    loaded_from_second, two
):
    item = loaded_from_second
    await item.fetch_all_links()
    await item.tag.set({Tag.name: "renamed"})
    first, second = two
    assert (
        await second[Tag.get_pymongo_collection().name].find_one(
            {"_id": item.tag.id}
        )
    )["name"] == "renamed"
    assert (
        await first[Tag.get_pymongo_collection().name].find_one(
            {"_id": item.tag.id}
        )
    )["name"] == "tag of first"


async def test_a_document_of_the_default_database_in_a_block_of_another_reads_its_own(
    two,
):
    _, second = two
    tag = Tag(name="plain")
    await tag.insert()
    await Item(name="plain item", tag=tag).insert()
    item = await Item.find_one(Item.name == "plain item")
    async with Database(second):
        await item.fetch_all_links()
    assert item.tag.name == "plain"


async def test_a_copy_and_a_pickle_of_the_document_do_not_take_the_database(
    loaded_from_second,
):
    item = loaded_from_second
    assert copy.deepcopy(item).tag == item.tag
    assert item.model_copy(deep=True).tag == item.tag
    assert pickle.loads(pickle.dumps(item)).tag == item.tag
    # a copy shares the database of its original (as a document does)
    again = copy.deepcopy(item)
    await again.fetch_all_links()
    assert again.tag.name == "tag of second"


async def test_a_loaded_target_keeps_its_database_when_it_is_linked_elsewhere(
    two,
):
    first, second = two
    tag = Tag(name="of first")
    await tag.insert()
    loaded = await Tag.find_one(Tag.id == tag.id)
    async with Database(second):
        await Item(name="x", tag=loaded).insert()
    assert loaded.remembered_database() is first


async def test_a_link_shared_with_a_new_document_keeps_its_database(
    loaded_from_second,
):
    item = loaded_from_second
    await Item(name="b", tag=item.tag).insert()
    found = await item.tag.fetch()
    assert found.name == "tag of second"


async def test_two_equal_database_objects_are_one_group_of_a_fetch_list(
    two,
):
    _, second = two
    again = second.client[second.name]
    assert again == second
    assert again is not second
    async with Database(second):
        one = Tag(name="one")
        await one.insert()
        other = Tag(name="two")
        await other.insert()
        await Item(name="a", tag=one).insert()
        await Item(name="b", tag=other).insert()
        first_item = await Item.find_one(Item.name == "a")
    async with Database(again):
        second_item = await Item.find_one(Item.name == "b")
    found = await Link.fetch_list([first_item.tag, second_item.tag])
    assert [t.name for t in found] == ["one", "two"]

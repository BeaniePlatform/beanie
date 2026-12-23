"""`restore()` and `delete()` of a query that sees deleted rows change what is
matched about the mark, and the criteria of the user stay as written (rows
D21, D24)."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True


class Limited(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True


class Owner(Document):
    name: str = ""


class Pet(Document):
    name: str = ""
    owner: Link[Owner]

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Item, Limited, Owner, Pet) as database:
        yield database


@pytest.fixture
async def items(database):
    for n in range(1, 5):
        await Item(n=n).insert()
    await Item.find(Item.n > 2).delete()  # n 3 and 4 are marked deleted


async def test_restore_brings_back_only_the_rows_of_the_criteria(
    database, items
):
    await Item.find(Item.n > 3, with_deleted=True).restore()
    assert sorted(item.n for item in await Item.find_all().to_list()) == [
        1,
        2,
        4,
    ]


async def test_a_delete_with_a_limit_counts_the_marked_rows_as_before(
    database,
):
    """The ids are read with all the rows of `with_deleted=True` (the limit
    counts the marked rows), and a marked row keeps its first mark."""
    for n in range(1, 7):
        await Limited(n=n).insert()
    await Limited.find(Limited.n < 3).delete()  # rows 1 and 2 are marked
    collection = Limited.get_pymongo_collection()
    marks = {
        row["n"]: row["_deleted_at"]
        async for row in collection.find({"_deleted_at": {"$ne": None}})
    }
    await (
        Limited.find(with_deleted=True).sort("n").limit(3).delete()
    )  # rows 1, 2, 3 are read, only row 3 is marked now
    live = await Limited.find_all().sort("n").to_list()
    assert [item.n for item in live] == [4, 5, 6]
    after = {
        row["n"]: row["_deleted_at"]
        async for row in collection.find({"n": {"$lt": 3}})
    }
    assert after == marks


async def test_a_delete_through_a_link_keeps_the_first_mark_of_a_marked_row(
    database,
):
    owner = await Owner(name="x").insert()
    first = await Pet(name="a", owner=owner).insert()
    await Pet(name="b", owner=owner).insert()
    await first.delete()
    collection = Pet.get_pymongo_collection()
    marked = (await collection.find_one({"name": "a"}))["_deleted_at"]

    await Pet.find(
        Pet.owner.name == "x", with_deleted=True, fetch_links=True
    ).delete()

    rows = {row["name"]: row["_deleted_at"] async for row in collection.find()}
    assert rows["a"] == marked
    assert rows["b"] is not None

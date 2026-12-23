"""What the query cache returns on a read: the same query is served from the
stored result, any change of the query is its own entry, a call with a length
and a class with a capacity of zero store nothing (docs odm/cache.md "How it
works" and the key parts of migrating-from-2x). A change that Beanie does not
see is a raw write on the collection: a cached read shows the old value, a
read from the database the new one."""

import pytest
from pydantic import BaseModel
from pymongo.collation import Collation

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str
    n: int = 0

    class Settings:
        use_cache = True


class NumberPart(BaseModel):
    n: int


class NamePart(BaseModel):
    name: str


async def raw_bump(model: type[Document]) -> None:
    """A write that does not pass through Beanie: nothing is cleared."""
    await model.get_pymongo_collection().update_many({}, {"$inc": {"n": 10}})


@pytest.fixture
async def items():
    async with init(Item):
        await Item.insert_many(
            [Item(name="a", n=1), Item(name="b", n=2), Item(name="c", n=3)]
        )
        yield


def many(
    *,
    least: int = 1,
    sort: str = "name",
    skip: int | None = None,
    limit: int = 3,
    projection: type[BaseModel] | None = None,
):
    query = Item.find(Item.n >= least).sort(sort)
    if skip is not None:
        query = query.skip(skip)
    query = query.limit(limit)
    if projection is not None:
        query = query.project(projection)
    return query


async def numbers(query) -> list[int]:
    return [row.n for row in await query.to_list()]


async def test_the_same_find_is_served_from_the_stored_result(items):
    assert await numbers(many()) == [1, 2, 3]
    await raw_bump(Item)

    assert await numbers(many()) == [1, 2, 3]


@pytest.mark.parametrize(
    "change",
    [
        {"sort": "-name"},
        {"skip": 1},
        {"limit": 2},
        {"least": 2},
        {"projection": NumberPart},
    ],
    ids=lambda change: next(iter(change)),
)
async def test_a_find_with_another_part_is_a_different_entry(items, change):
    await numbers(many())
    await raw_bump(Item)

    changed = await numbers(many(**change))

    assert changed
    assert all(value >= 11 for value in changed)


async def test_find_one_is_served_from_the_stored_result_until_the_query_changes(
    items,
):
    first = await Item.find_one(Item.name == "a")
    assert first is not None
    await raw_bump(Item)

    again = await Item.find_one(Item.name == "a")
    other = await Item.find_one(Item.name == "b")
    projected = await Item.find_one(
        Item.name == "a", projection_model=NamePart
    )

    assert again is not None
    assert again.n == 1
    assert other is not None
    assert other.n == 12
    assert projected is not None
    assert projected.name == "a"


def aggregation(
    stages=None,
    *,
    sort: str = "name",
    skip: int | None = None,
    limit: int | None = None,
    projection_model: type[BaseModel] | None = None,
):
    query = Item.aggregate(
        stages if stages is not None else [{"$match": {"n": {"$gt": 0}}}],
        projection_model=projection_model,
    ).sort(sort)
    if skip is not None:
        query = query.skip(skip)
    if limit is not None:
        query = query.limit(limit)
    return query


def number_of(row: dict | NumberPart) -> int:
    return row.n if isinstance(row, NumberPart) else row["n"]


@pytest.mark.parametrize(
    "change",
    [
        {"stages": [{"$match": {"n": {"$gt": 1}}}]},
        {"sort": "-name"},
        {"skip": 1},
        {"limit": 2},
        {"projection_model": NumberPart},
    ],
    ids=lambda change: next(iter(change)),
)
async def test_an_aggregation_with_another_part_is_a_different_entry(
    items, change
):
    first = [number_of(row) for row in await aggregation().to_list()]
    assert first == [1, 2, 3]
    await raw_bump(Item)

    same = [number_of(row) for row in await aggregation().to_list()]
    changed = [number_of(row) for row in await aggregation(**change).to_list()]

    assert same == first
    assert changed
    assert all(value >= 11 for value in changed)


class Owner(Document):
    name: str


class Pet(Document):
    name: str
    owner: Link[Owner] | None = None

    class Settings:
        use_cache = True


@pytest.mark.parametrize("one", [False, True], ids=["find", "find_one"])
async def test_a_read_with_links_does_not_share_a_result_with_a_plain_read(
    one,
):
    async with init(Owner, Pet):
        owner = await Owner(name="o").insert()
        await Pet(name="a", owner=owner).insert()

        async def read(**options):
            if one:
                return [await Pet.find_one(Pet.name == "a", **options)]
            return await Pet.find(Pet.name == "a", **options).to_list()

        plain = await read()
        linked = await read(fetch_links=True)
        plain_again = await read()

    assert isinstance(plain[0].owner, Link)
    assert isinstance(linked[0].owner, Owner)
    assert isinstance(plain_again[0].owner, Link)


class Target(Document):
    name: str

    class Settings:
        use_soft_delete = True


class Holder(Document):
    name: str
    target: Link[Target] | None = None

    class Settings:
        use_cache = True


@pytest.mark.parametrize("one", [False, True], ids=["find", "find_one"])
@pytest.mark.parametrize(
    "with_deleted_first", [False, True], ids=["hidden_first", "deleted_first"]
)
async def test_with_deleted_is_a_different_entry(one, with_deleted_first):
    async with init(Target, Holder):
        target = await Target(name="t").insert()
        await Holder(name="h", target=target).insert()
        await target.delete()

        async def shown(**options) -> bool:
            if one:
                holder = await Holder.find_one(
                    Holder.name == "h", fetch_links=True, **options
                )
            else:
                holder = (
                    await Holder.find(
                        Holder.name == "h", fetch_links=True, **options
                    ).to_list()
                )[0]
            assert holder is not None
            return isinstance(holder.target, Target)

        if with_deleted_first:
            deleted = await shown(with_deleted=True)
            hidden = await shown()
        else:
            hidden = await shown()
            deleted = await shown(with_deleted=True)

    assert hidden is False
    assert deleted is True


class Word(Document):
    name: str

    class Settings:
        use_cache = True


async def test_the_collation_of_an_aggregation_is_part_of_its_entry():
    pipeline = [{"$sort": {"name": 1}}, {"$project": {"name": 1, "_id": 0}}]
    async with init(Word):
        await Word.insert_many([Word(name="a"), Word(name="B")])

        plain = await Word.aggregate(pipeline).to_list()
        folded = await Word.aggregate(
            pipeline, collation=Collation(locale="en")
        ).to_list()

    assert [row["name"] for row in plain] == ["B", "a"]
    assert [row["name"] for row in folded] == ["a", "B"]


async def test_the_same_arguments_of_an_aggregation_share_one_entry():
    pipeline = [{"$sort": {"name": 1}}, {"$project": {"name": 1, "_id": 0}}]
    async with init(Word):
        await Word.insert_many([Word(name="a"), Word(name="B")])
        first = await Word.aggregate(
            pipeline, collation=Collation(locale="en")
        ).to_list()
        await Word.get_pymongo_collection().update_many(
            {}, {"$set": {"name": "raw"}}
        )

        second = await Word.aggregate(
            pipeline, collation=Collation(locale="en")
        ).to_list()

    assert second == first
    assert [row["name"] for row in second] == ["a", "B"]


class Number(Document):
    n: int

    class Settings:
        use_cache = True


@pytest.fixture
async def numbers_database():
    async with init(Number):
        await Number.insert_many([Number(n=i) for i in range(10)])
        yield


async def test_a_short_list_is_not_served_to_the_full_query_and_back(
    numbers_database,
):
    short = await Number.find().sort(Number.n).to_list(3)
    full = await Number.find().sort(Number.n).to_list()
    short_again = await Number.find().sort(Number.n).to_list(3)

    assert [row.n for row in short] == [0, 1, 2]
    assert [row.n for row in full] == list(range(10))
    assert [row.n for row in short_again] == [0, 1, 2]


async def test_an_aggregation_with_a_length_does_not_share_with_the_full_one(
    numbers_database,
):
    pipeline = [{"$sort": {"n": 1}}]

    short = await Number.aggregate(pipeline).to_list(2)
    full = await Number.aggregate(pipeline).to_list()

    assert [row["n"] for row in short] == [0, 1]
    assert len(full) == 10


async def test_a_call_with_a_length_does_not_store_its_result(
    numbers_database,
):
    await Number.find().sort(Number.n).to_list(3)
    await Number.get_pymongo_collection().update_many({}, {"$inc": {"n": 100}})

    again = await Number.find().sort(Number.n).to_list(3)

    assert [row.n for row in again] == [100, 101, 102]


async def test_find_one_is_not_affected_by_a_call_with_a_length(
    numbers_database,
):
    await Number.find().sort(Number.n).to_list(3)

    one = await Number.find_one(Number.n == 7)

    assert one is not None
    assert one.n == 7


class Nothing(Document):
    n: int

    class Settings:
        use_cache = True
        cache_capacity = 0


async def test_a_class_with_a_capacity_of_zero_reads_the_database_every_time():
    async with init(Nothing):
        await Nothing(n=1).insert()
        assert len(await Nothing.find().to_list()) == 1
        await Nothing.get_pymongo_collection().insert_one({"n": 2})

        assert len(await Nothing.find().to_list()) == 2

"""`distinct(key)` lists the different values of a field: on the class and on
a find query, with a filter, with links, in a family and with soft delete
(docs/odm/aggregate.md, "Distinct values")."""

import pytest
from bson import ObjectId
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
from beanie.fields import Link
from beanie.operators import In
from tests.support.database import init

pytestmark = pytest.mark.feature


class Inner(BaseModel):
    integer: int = 0


class Entry(Document):
    integer: int
    string: str
    nested: Inner
    values: list[str] = []


class Note(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True


class Vehicle(Document):
    color: str

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int = 4


class Truck(Vehicle):
    load: int = 0


class Lock(Document):
    k: int = 0


class Door(Document):
    t: int = 0
    locks: list[Link[Lock]] = []


class House(Document):
    name: str = ""
    height: int = 0
    door: Link[Door] | None = None


class Big(Document):
    big: str = ""


@pytest.fixture
async def database():
    async with init(
        Entry, Note, Vehicle, Car, Truck, Lock, Door, House, Big
    ) as database:
        yield database


@pytest.fixture
async def entries(database):
    rows = [
        (0, "test_0", 0, ["a", "b"]),
        (0, "test_0", 1, ["b", "c"]),
        (1, "test_1", 1, ["c", "d"]),
        (2, "test_2", 2, ["d", "e"]),
        (3, "test_3", 3, []),
    ]
    for integer, string, nested, values in rows:
        await Entry(
            integer=integer,
            string=string,
            nested=Inner(integer=nested),
            values=values,
        ).insert()


@pytest.fixture
async def session(database):
    async with database.client.start_session() as session:
        yield session


# --------------------------------------------- the values of a field


async def test_the_values_are_unique(entries):
    assert sorted(await Entry.distinct("integer", {})) == [0, 1, 2, 3]

    await Entry(integer=0, string="test_0", nested=Inner()).insert()

    # A duplicate value does not add a new entry to the list.
    assert sorted(await Entry.distinct("integer", {})) == [0, 1, 2, 3]


async def test_a_new_value_shows_at_once(entries):
    original = await Entry.distinct("string", {})

    await Entry(integer=9, string="test_9", nested=Inner()).insert()

    updated = await Entry.distinct("string", {})
    assert sorted(original) == ["test_0", "test_1", "test_2", "test_3"]
    assert sorted(updated) == [*sorted(original), "test_9"]


@pytest.mark.parametrize(
    "build_query, field, expected",
    [
        (lambda: Entry.find(), "integer", [0, 1, 2, 3]),
        (lambda: Entry.find(Entry.integer > 1), "integer", [2, 3]),
        (lambda: Entry.find(Entry.integer == 0), "string", ["test_0"]),
        (lambda: Entry.find(Entry.integer == 999), "string", []),
        (lambda: Entry.find(Entry.integer == 0), "nested.integer", [0, 1]),
        (lambda: Entry.find(In(Entry.integer, [0, 2])), "integer", [0, 2]),
        (lambda: Entry.find(Entry.integer != 0), "integer", [1, 2, 3]),
    ],
)
async def test_distinct_over_a_filtered_query(
    entries, build_query, field, expected
):
    assert sorted(await build_query().distinct(field)) == expected


async def test_distinct_sees_the_combined_filter_of_chained_find_calls(
    entries,
):
    values = (
        await Entry.find(Entry.integer >= 0)
        .find(Entry.integer <= 1)
        .distinct("integer")
    )

    assert sorted(values) == [0, 1]


async def test_the_class_method_agrees_with_the_query_method(entries):
    assert sorted(await Entry.distinct("integer")) == sorted(
        await Entry.find_all().distinct("integer")
    )


async def test_distinct_takes_key_and_filter_by_name_or_by_position(
    entries, session
):
    assert sorted(await Entry.distinct(key="string")) == [
        "test_0",
        "test_1",
        "test_2",
        "test_3",
    ]
    assert await Entry.distinct("string", {"integer": 1}) == ["test_1"]
    assert await Entry.distinct("string", Entry.integer == 1) == ["test_1"]
    assert await Entry.distinct("string", filter={"integer": 1}) == ["test_1"]
    assert await Entry.distinct("string", {"integer": 1}, session=session) == [
        "test_1"
    ]


# ---------------------------------------------- soft delete and family


async def test_a_soft_deleted_document_is_not_in_distinct(database):
    await Note(text="live").insert()
    gone = await Note(text="gone").insert()
    await gone.delete()

    assert await Note.distinct("text") == ["live"]
    assert sorted(await Note.distinct("text", with_deleted=True)) == [
        "gone",
        "live",
    ]
    assert sorted(await Note.find(with_deleted=True).distinct("text")) == [
        "gone",
        "live",
    ]
    assert sorted(await Note.find().distinct("text", with_deleted=True)) == [
        "gone",
        "live",
    ]


async def test_the_filter_still_works_with_soft_delete(database):
    await Note(text="toys").insert()
    await Note(text="games").insert()
    gone = await Note(text="shoes").insert()
    await gone.delete()

    assert await Note.distinct("text", filter={"text": "games"}) == ["games"]


async def test_pymongo_still_sees_everything(database):
    await Note(text="live").insert()
    gone = await Note(text="gone").insert()
    await gone.delete()

    raw = await Note.get_pymongo_collection().distinct("text")

    assert sorted(raw) == ["gone", "live"]


async def test_a_child_class_sees_only_its_own_values(database):
    await Car(color="red").insert()
    await Truck(color="blue").insert()

    assert await Car.distinct("color") == ["red"]
    assert await Truck.distinct("color") == ["blue"]


async def test_with_children_adds_the_family(database):
    await Car(color="red").insert()
    await Truck(color="blue").insert()

    # like find(): the root class alone has no documents of its own here
    assert await Vehicle.distinct("color") == []
    for values in (
        await Vehicle.distinct("color", with_children=True),
        await Vehicle.find().distinct("color", with_children=True),
        await Vehicle.find(with_children=True).distinct("color"),
    ):
        assert sorted(values) == ["blue", "red"]


# ------------------------------------------- links and the query itself


async def _door_with_a_lock() -> Door:
    lock = await Lock(k=1).insert()
    return await Door(t=1, locks=[lock]).insert()


async def test_distinct_with_fetch_links_reads_the_documents_own_field(
    database,
):
    door = await _door_with_a_lock()
    for height, name in ((3, "oak"), (3, "pine"), (9, "birch"), (3, "elm")):
        await House(door=door, height=height, name=name).insert()

    result = await House.find(House.height == 3, fetch_links=True).distinct(
        "name"
    )

    assert sorted(result) == ["elm", "oak", "pine"]


async def test_distinct_with_fetch_links_reads_a_linked_documents_field(
    database,
):
    door = await _door_with_a_lock()
    for height, name in ((5, "a"), (5, "b"), (11, "c")):
        await House(door=door, height=height, name=name).insert()

    result = await House.find(House.door.t == 1, fetch_links=True).distinct(
        "height"
    )

    assert sorted(result) == [5, 11]


@pytest.mark.parametrize("links", [False, True])
async def test_sort_skip_and_limit_are_ignored(database, links):
    door = await _door_with_a_lock()
    for height, name in ((1, "elm"), (2, "oak"), (3, "pine"), (4, "pine")):
        await House(door=door, height=height, name=name).insert()
    query = House.find(fetch_links=links).sort("height").skip(1).limit(1)
    before = query.to_pipeline()

    result = await query.distinct("name")

    assert sorted(result) == ["elm", "oak", "pine"]
    assert query.to_pipeline() == before
    assert await query.to_list() != []


async def test_the_session_of_the_call_reaches_the_command(entries, session):
    query = Entry.find(Entry.integer >= 2)

    values = await query.distinct("integer", session=session)

    assert sorted(values) == [2, 3]


async def test_the_settings_of_distinct_are_not_taken_by_position(
    entries, session
):
    with pytest.raises(TypeError):
        await Entry.distinct("string", None, session)
    with pytest.raises(TypeError):
        await Entry.distinct("string", None, None, True)
    with pytest.raises(TypeError):
        await Entry.find_all().distinct("string", session)


# ------------------------------------------------------ the big answer


async def test_a_result_over_16_mb_is_the_error_of_the_server_without_links(
    database,
):
    collection = Big.get_pymongo_collection()
    await collection.insert_many(
        [
            {"big": f"{i:03d}" + "y" * 1_000_000, "oid": ObjectId()}
            for i in range(20)
        ]
    )

    with pytest.raises(BeanieError) as caught:
        await Big.find().distinct("big")

    assert not isinstance(caught.value, QueryError)


async def test_a_result_over_16_mb_has_no_limit_with_fetch_links(database):
    collection = Big.get_pymongo_collection()
    await collection.insert_many(
        [{"big": f"{i:03d}" + "y" * 1_000_000} for i in range(20)]
    )

    values = await Big.find(fetch_links=True).distinct("big")

    assert len(values) == 20

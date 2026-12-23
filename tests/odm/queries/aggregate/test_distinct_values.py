"""The answer of `distinct` is the one of the `distinct` command of MongoDB,
in plain mode and with `fetch_links=True`: dotted keys through lists, a number
as a position, linked documents, odd-looking parts of a key (docs/odm/
aggregate.md, "The rules of the answer")."""

import pytest
from pydantic import ConfigDict, Field

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Target(Document):
    number: int = 0
    tags: list[str] = []


class Loose(Document):
    model_config = ConfigDict(extra="allow")

    full: str = Field("", alias="fn")
    label: str | None = None
    one: Link[Target] | None = None
    many: list[Link[Target]] = []


class Order(Document):
    owner: Link[Target] | None = None
    marks: dict[str, int] = {}
    tags: list[str] = []


RAW = [
    {"boxes": [{"label": "x"}, {"label": "y"}]},
    {"boxes": [{"label": "y"}]},
    {"boxes": []},
    {},
    {"a": [{"b": [{"c": 1}, {"c": 2}]}, {"b": [{"c": 2}]}]},
    {"vv": {"k": [1, 2]}},
    {"vv": [1, [2]]},
    {"vv": "1"},
    {"tags": ["a", "b"]},
    {"tags": ["b", "c"]},
    {"tags": []},
    {"tags": [["x", "y"], ["z"]]},
    {"boxes": [{"label": None}, {}]},
    {"v": 1},
    {"v": "1"},
    {"v": 1.0},
    {"v": True},
    {"v": None},
    {"v": {"p": 1}},
    {"label": "a"},
    {"label": "A"},
    {"deep": [[{"q": 1}], {"q": 2}]},
    {"pos": [{"q": [5, 6]}, {"q": 7}, "text"]},
    {"fn": "stored"},
    {"m": [{"0": 1, "z": True}, []]},
    {"m": [{"b": 2}, {"0": 9}]},
]

KEYS = [
    "boxes.label",
    "boxes",
    "boxes.0",
    "boxes.0.label",
    "boxes.1.label",
    "a",
    "a.b",
    "a.b.c",
    "a.b.c.d",
    "a.0",
    "a.0.b",
    "a.0.b.1.c",
    "vv",
    "vv.k",
    "vv.k.0",
    "vv.0",
    "tags",
    "tags.0",
    "tags.1",
    "tags.0.0",
    "v",
    "v.p",
    "zzz",
    "label",
    "_id",
    "fn",
    "deep",
    "deep.q",
    "deep.0",
    "deep.0.q",
    "pos.q",
    "pos.q.1",
    "pos.2",
    "m.0",
    "m.1",
    "m.0.0",
    "m.0.z",
]


def canon(value):
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float):
        return ("num", float(value))
    if isinstance(value, list):
        return ("list", tuple(canon(item) for item in value))
    if isinstance(value, dict):
        return ("doc", tuple((k, canon(v)) for k, v in value.items()))
    return (type(value).__name__, value)


def as_set(values):
    return sorted((canon(value) for value in values), key=repr)


@pytest.fixture
async def database():
    async with init(Target, Loose, Order) as database:
        yield database


@pytest.fixture
async def raw_docs(database):
    collection = Loose.get_pymongo_collection()
    await collection.insert_many([dict(item) for item in RAW])
    return collection


@pytest.fixture
async def linked(database):
    first = await Target(number=1, tags=["a", "b"]).insert()
    second = await Target(number=2, tags=["b"]).insert()
    third = await Target(number=3).insert()
    await Loose(one=first, many=[first, second]).insert()
    await Loose(one=second, many=[second]).insert()
    await Loose().insert()
    await Loose(one=third, many=[third, second]).insert()
    await Target.get_pymongo_collection().delete_one({"_id": third.id})
    return first


# ---------------------------------------------- the answer of the server


@pytest.mark.parametrize("key", KEYS)
async def test_both_modes_give_the_answer_of_the_server(raw_docs, key):
    wanted = as_set(await raw_docs.distinct(key))

    assert as_set(await Loose.find().distinct(key)) == wanted
    assert as_set(await Loose.find(fetch_links=True).distinct(key)) == wanted


async def test_the_known_rows_of_the_table(raw_docs):
    query = Loose.find(fetch_links=True)

    assert set(await query.distinct("boxes.label")) == {"x", "y", None}
    assert set(await query.distinct("a.b.c")) == {1, 2}
    assert set(await query.distinct("vv.k")) == {1, 2}
    assert set(await query.distinct("zzz")) == set()
    assert as_set(await query.distinct("v")) == as_set(
        [1, "1", True, None, {"p": 1}]
    )
    assert set(await query.distinct("label")) == {"a", "A"}
    assert as_set(await query.distinct("tags")) == as_set(
        ["a", "b", "c", ["x", "y"], ["z"]]
    )
    assert as_set(await query.distinct("tags.0")) == as_set(
        ["a", "b", "x", "y"]
    )


async def test_the_filter_counts_in_both_modes(raw_docs):
    for links in (False, True):
        query = Loose.find(Loose.label == "a", fetch_links=links)
        assert await query.distinct("label") == ["a"]
        chained = Loose.find(fetch_links=links).find({"v": 1})
        assert as_set(await chained.distinct("v")) == as_set([1])


async def test_a_number_over_a_document_is_the_field_of_that_name(database):
    collection = Loose.get_pymongo_collection()
    await collection.insert_many([{"m": {"0": 5}}, {"m": {"1": 6}}])

    for links in (False, True):
        query = Loose.find(fetch_links=links)
        assert await query.distinct("m.0") == [5]


# ------------------------------------------------------- linked documents


async def test_linked_documents_one_link(linked):
    query = Loose.find(fetch_links=True)

    assert set(await query.distinct("one.number")) == {1, 2}
    assert set(await query.distinct("one.tags")) == {"a", "b"}


async def test_linked_documents_a_list_of_links(linked):
    query = Loose.find(fetch_links=True)

    assert set(await query.distinct("many.number")) == {1, 2}
    assert set(await query.distinct("many.tags")) == {"a", "b"}


async def test_a_broken_link_adds_nothing(linked):
    values = await Loose.find(fetch_links=True).distinct("many.number")

    assert None not in values
    assert sorted(values) == [1, 2]


async def test_the_link_field_itself_gives_the_documents(linked):
    values = await Loose.find(fetch_links=True).distinct("one")

    assert None in values
    documents = [value for value in values if isinstance(value, dict)]
    assert sorted(item["number"] for item in documents) == [1, 2]


async def test_the_link_without_fetch_is_the_plain_command(linked):
    values = await Loose.find().distinct("one")

    assert len([v for v in values if v is not None]) >= 2


async def test_the_id_through_a_link_path_is_not_checked(linked):
    query = Loose.find(fetch_links=True)

    assert await query.distinct("one.id") == []
    assert len(await query.distinct("one._id")) >= 2


# ------------------------------------- parts that only look like numbers


@pytest.fixture
async def orders(database):
    owner = await Target(number=1).insert()
    await Order(
        owner=owner,
        marks={"²": 7, "99999999999999999999": 8},
        tags=["a", "b"],
    ).insert()


@pytest.mark.parametrize(
    "path, expected",
    [("marks.²", [7]), ("marks.99999999999999999999", [8])],
)
async def test_a_part_that_is_not_a_position_is_a_field_name(
    orders, path, expected
):
    assert await Order.find(fetch_links=True).distinct(path) == expected


async def test_a_plain_number_is_still_a_position(orders):
    assert await Order.find(fetch_links=True).distinct("tags.1") == ["b"]


async def test_other_odd_looking_parts_are_field_names(orders):
    await Order.get_pymongo_collection().insert_one(
        {"marks": {"٣": 1, "2147483648": 2}, "tags": []}
    )
    query = Order.find(fetch_links=True)

    assert 1 in await query.distinct("marks.٣")
    assert 2 in await query.distinct("marks.2147483648")

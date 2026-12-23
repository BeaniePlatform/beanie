"""The sort, skip and limit of the aggregation query work on the result of
your stages: the keys, `merge`, `clear_sort`, a repeated field and a bad key
(docs/odm/aggregate.md, "Cut the result of your stages")."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import AggregationQuery
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str = ""
    rank: int = 0
    score: int = 0


@pytest.fixture
async def database():
    async with init(Item) as database:
        yield database


def sort_of(query):
    """The `$sort` stage of the pipeline of a query, as a list of pairs."""
    for stage in query.get_aggregation_pipeline():
        if "$sort" in stage:
            return list(stage["$sort"].items())
    return []


def pairs(*texts):
    out = []
    for text in texts:
        if text.startswith("-"):
            out.append((text[1:], -1))
        else:
            out.append((text.lstrip("+"), 1))
    return out


def grouped():
    return Item.find().aggregate(
        [
            {
                "$group": {
                    "_id": "$rank",
                    "total": {"$sum": "$score"},
                    "name": {"$first": "$name"},
                }
            }
        ]
    )


async def fill_groups():
    rows = [(1, 5, "x"), (2, 1, "y"), (3, 5, "w"), (4, 3, "z")]
    for rank, score, name in rows:
        await Item(rank=rank, score=score, name=name).insert()


async def fill_grid():
    for rank, score in [(1, 2), (1, 1), (2, 1), (2, 2)]:
        await Item(rank=rank, score=score).insert()


async def test_the_aggregation_query_sorts_after_the_stages(database):
    await fill_groups()
    query = grouped()
    assert isinstance(query, AggregationQuery)

    query = query.sort("-total", "name")

    assert sort_of(query) == pairs("-total", "name")
    got = await query.to_list()
    assert [(r["total"], r["name"]) for r in got] == [
        (5, "w"),
        (5, "x"),
        (3, "z"),
        (1, "y"),
    ]
    query = query.sort("total", merge=True)
    assert sort_of(query) == pairs("name", "total")
    got = await query.to_list()
    assert [r["name"] for r in got] == ["w", "x", "y", "z"]


def test_the_aggregation_query_refuses_a_repeat(database):
    query = grouped().sort("-total", "name")

    with pytest.raises(QueryError) as caught:
        query = query.sort("total")
    assert "clear_sort()" in str(caught.value)
    assert sort_of(query) == pairs("-total", "name")

    fresh = grouped()
    with pytest.raises(QueryError) as caught:
        fresh = fresh.sort("_id", "-_id")
    assert "'_id'" in str(caught.value)
    assert sort_of(fresh) == []

    with pytest.raises(QueryError):
        query = query.sort("x", "-x", merge=True)
    assert sort_of(query) == pairs("-total", "name")


async def test_the_aggregation_query_clear_sort(database):
    await fill_groups()
    query = grouped().sort("-total", "name").skip(1).limit(2)

    query = query.clear_sort()

    assert sort_of(query) == []
    stages = query.get_aggregation_pipeline()
    assert not any("$sort" in stage for stage in stages)
    assert stages[-2:] == [{"$skip": 1}, {"$limit": 2}]
    query = query.clear_sort().sort("name")
    assert sort_of(query) == pairs("name")
    assert [r["name"] for r in await query.to_list()] == ["x", "y"]


async def test_the_aggregation_query_without_stages(database):
    await fill_grid()
    query = Item.find().aggregate([])

    query = query.sort("rank", "score")
    query = query.sort("rank", merge=True)

    assert sort_of(query) == pairs("score", "rank")
    got = [(r["rank"], r["score"]) for r in await query.to_list()]
    assert got == [(1, 1), (2, 1), (1, 2), (2, 2)]


def test_the_aggregation_query_order_of_the_parts(database):
    query = grouped().limit(2).skip(1).sort("-total")

    stages = query.get_aggregation_pipeline()

    assert [next(iter(s)) for s in stages] == [
        "$group",
        "$sort",
        "$skip",
        "$limit",
    ]


@pytest.mark.parametrize(
    "bad",
    [("a",), ("a", 1, 2), ("a", 5), ("a", "asc"), "", "-", "+", 7, [["a"]]],
)
def test_the_aggregation_query_refuses_a_bad_key(database, bad):
    query = grouped().sort("total")

    with pytest.raises(QueryError):
        query = query.sort(bad)

    assert sort_of(query) == pairs("total")


async def test_the_aggregation_query_does_not_check_the_text_id(database):
    await fill_groups()
    query = Item.find().aggregate(
        [{"$project": {"_id": 0, "id": "$rank", "name": 1}}]
    )

    query = query.sort("-id")

    assert [r["id"] for r in await query.to_list()] == [4, 3, 2, 1]
    plain = grouped().sort("id")
    assert sort_of(plain) == pairs("id")
    assert len(await plain.to_list()) == 4
    with pytest.raises(QueryError):
        Item.find().sort("id")


@pytest.mark.parametrize("given", [(), (None,), ([],), ([None],), ("a", None)])
def test_the_aggregation_query_refuses_none_and_no_keys(database, given):
    query = grouped().sort("-total")

    with pytest.raises(QueryError):
        query = query.sort(*given)
    with pytest.raises(QueryError):
        query = query.sort(*given, merge=True)
    with pytest.raises(QueryError):
        query = query.sort(merge=True)

    assert sort_of(query) == pairs("-total")


def test_the_aggregation_query_takes_a_list_of_keys(database):
    query = grouped().sort(["-total", ("name", 1)])
    assert sort_of(query) == pairs("-total", "name")

    with pytest.raises(QueryError):
        query = query.sort([["a"]])

    query = query.sort(["total", "x"], merge=True)
    assert sort_of(query) == pairs("name", "total", "x")

"""The order of a page: the id is the last sort key, a query without a sort
is ordered by `_id` in every mode, and the sort of the query is not changed
(docs/odm/pagination.md, "The `id` is added as the last sort key")."""

import base64

import pytest
from bson import ObjectId, json_util

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature

NAMES = ["tea", "coffee", "milk", "cake", "jam", "rice", "salt"]


class Owner(Document):
    title: str = ""


class Row(Document):
    name: str = ""
    rank: int = 0
    group: int = 0
    owner: Link[Owner] | None = None


class Shelf(Document):
    name: str
    price: float = 1.0


@pytest.fixture
async def database():
    async with init(Owner, Row, Shelf) as database:
        yield database


@pytest.fixture(params=[False, True], ids=["plain", "links"])
def links(request):
    return request.param


def cursor_keys(page):
    """The sort keys a page was read with: the cursor of the next page holds
    them (a page that has a next page)."""
    padded = page.next + "=" * (-len(page.next) % 4)
    data = json_util.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    return [(name, way) for name, way in data["sort"]]


def sort_of(query):
    """The `$sort` stage of the pipeline of a query, as a list of pairs."""
    for stage in query.to_pipeline():
        if "$sort" in stage:
            return list(stage["$sort"].items())
    return []


async def fill_shelf():
    # the rows are written in the REVERSE order of their ids, so the natural
    # order of the collection is not the id order and an unsorted query
    # cannot pass by luck
    for position in reversed(range(len(NAMES))):
        await Shelf(
            id=ObjectId(f"{position + 1:024x}"), name=NAMES[position]
        ).insert()


# ------------------------------------------------- the id as a last key


async def test_pagination_without_a_sort_adds_the_id_once(database, links):
    for number in range(5):
        await Row(rank=number).insert()
    query = Row.find(fetch_links=links)

    page = await query.paginate(limit=2)

    assert cursor_keys(page) == [("_id", 1)]
    assert sort_of(query) == []
    assert len(page.items) == 2


async def test_pagination_with_a_sort_without_the_id(database, links):
    for number in range(5):
        await Row(rank=number).insert()
    query = Row.find(fetch_links=links).sort("rank", "-group")

    page = await query.paginate(limit=2)

    assert cursor_keys(page) == [("rank", 1), ("group", -1), ("_id", 1)]
    assert sort_of(query) == [("rank", 1), ("group", -1)]


@pytest.mark.parametrize(
    "key, way", [("_id", 1), ("-_id", -1)], ids=["asc", "desc"]
)
async def test_pagination_with_a_sort_that_has_the_id(
    database, links, key, way
):
    for number in range(5):
        await Row(rank=number).insert()
    query = Row.find(fetch_links=links).sort("rank", key)

    page = await query.paginate(limit=2)

    assert cursor_keys(page) == [("rank", 1), ("_id", way)]
    assert sort_of(query) == [("rank", 1), ("_id", way)]


async def test_pagination_reads_a_merged_and_a_cleared_sort(database, links):
    for number in range(4):
        await Row(rank=number, group=number % 2).insert()
    query = Row.find(fetch_links=links).sort("group", "rank")
    query = query.sort("group", merge=True)

    page = await query.paginate(limit=3)

    assert cursor_keys(page) == [("rank", 1), ("group", 1), ("_id", 1)]
    assert [(i.rank, i.group) for i in page.items] == [(0, 0), (1, 1), (2, 0)]

    query = query.clear_sort().sort("-rank")
    page = await query.paginate(limit=3)

    assert cursor_keys(page) == [("rank", -1), ("_id", 1)]
    assert [i.rank for i in page.items] == [3, 2, 1]


@pytest.mark.parametrize("sign", ["", "-"])
async def test_a_query_sorted_by_id_is_cut_into_pages_without_a_repeat(
    database, sign
):
    for name in "abcde":
        await Row(name=name).insert()
    query = Row.find().sort(f"{sign}_id")

    first = await query.paginate(limit=2)
    second = await query.paginate(limit=2, cursor=first.next)

    names = [row.name for row in first.items + second.items]
    expected = list("abcd") if sign == "" else list("edcb")
    assert names == expected


# ------------------------------------------------------ no sort at all


async def walk_with_skip(query):
    seen, skip = [], 0
    while True:
        page = await query.paginate(limit=3, skip=skip)
        seen += [item.name for item in page.items]
        if not page.has_more:
            return seen
        skip += 3


async def walk_with_cursor(query):
    seen, cursor = [], None
    while True:
        page = await query.paginate(limit=3, cursor=cursor)
        seen += [item.name for item in page.items]
        if not page.has_more:
            return seen
        cursor = page.next


async def walk_with_after(query):
    seen, last = [], None
    while True:
        page = await query.paginate(limit=3, after=last)
        seen += [item.name for item in page.items]
        if not page.has_more:
            return seen
        last = page.items[-1].id


@pytest.mark.parametrize(
    "walk", [walk_with_skip, walk_with_cursor, walk_with_after]
)
async def test_without_sort_every_mode_walks_in_id_order(database, walk):
    await fill_shelf()

    assert await walk(Shelf.find()) == NAMES  # NAMES is the id order


async def test_without_sort_the_first_page_has_no_error_and_a_total(database):
    await fill_shelf()

    page = await Shelf.find().paginate(limit=2)

    assert [item.name for item in page.items] == NAMES[:2]
    assert page.total == len(NAMES)


async def test_the_sort_of_the_user_comes_first_and_id_breaks_ties(database):
    await fill_shelf()

    # every price is 1.0: the tie is broken by the id, ascending
    by_price = await Shelf.find().sort("price").paginate(limit=7)
    assert [item.name for item in by_price.items] == NAMES
    # the name is unique: it decides, the id does not come first
    by_name = await Shelf.find().sort("-name").paginate(limit=7)
    assert [item.name for item in by_name.items] == sorted(NAMES, reverse=True)

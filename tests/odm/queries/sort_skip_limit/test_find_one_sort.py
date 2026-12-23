"""The sort of `find_one` (docs/odm/find.md, "`find_one(sort=...)` follows the
same rules"): a field named twice, the text `id`, a None key and an empty sort
are a `QueryError` with a hint when the query is built, before anything is
sent, in the plain read and in the read that fetches links. A good sort is
read as the many-query reads it."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    title: str = ""


class Item(Document):
    name: str = ""
    price: int = 0
    stock: int = 0
    owner: Link[Owner] | None = None


@pytest.fixture
async def database():
    async with init(Owner, Item) as database:
        yield database


@pytest.fixture(params=["plain", "links"])
def links(request):
    return request.param == "links"


BAD = [
    pytest.param(
        [("price", 1), ("price", -1)], "twice", id="field-twice-opposite"
    ),
    pytest.param([("price", 1), ("price", 1)], "twice", id="field-twice-same"),
    pytest.param("id", "'id'", id="text-id"),
    pytest.param([("id", 1)], "'id'", id="text-id-in-pair"),
    pytest.param([], "at least one", id="empty"),
]


@pytest.mark.parametrize("sort, word", BAD)
def test_find_one_refuses_a_bad_sort_when_it_is_built(
    links, sort, word, database
):
    with pytest.raises(QueryError) as error:
        Item.find_one(Item.price > 0, sort=sort, fetch_links=links)
    assert word in str(error.value)


@pytest.mark.parametrize("sort, word", BAD)
def test_a_find_one_of_a_query_refuses_a_bad_sort(links, sort, word, database):
    query = Item.find_one(Item.price > 0, fetch_links=links)
    with pytest.raises(QueryError):
        query.find_one(sort=sort)


def test_find_one_refuses_a_none_key_inside_a_sort(links, database):
    with pytest.raises(QueryError) as error:
        Item.find_one(sort=[None], fetch_links=links)
    assert "None" in str(error.value)


@pytest.mark.parametrize(
    "sort, first",
    [
        (["price", "stock"], (1, 1)),
        (["-price", "-stock"], (2, 2)),
        ([("price", 1), ("stock", -1)], (1, 2)),
        ([("price", -1), ("stock", 1)], (2, 1)),
        (["-price", "stock"], (2, 1)),
    ],
)
async def test_find_one_reads_a_good_sort_as_the_many_query_does(
    links, sort, first, database
):
    for price, stock in [(1, 1), (1, 2), (2, 1), (2, 2)]:
        await Item(price=price, stock=stock).insert()
    found = await Item.find_one(sort=sort, fetch_links=links)
    many = await Item.find(sort=sort, fetch_links=links).first_or_none()
    assert (found.price, found.stock) == first
    assert (many.price, many.stock) == first


async def test_find_one_takes_a_single_pair_as_the_sort(links, database):
    for price in (3, 1, 2):
        await Item(price=price).insert()
    found = await Item.find_one(sort=("price", -1), fetch_links=links)
    many = await Item.find(
        sort=("price", -1), fetch_links=links
    ).first_or_none()
    assert found.price == many.price == 3

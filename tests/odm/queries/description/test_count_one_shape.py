"""`count()` has one counting shape: the stages that select the rows, then
`$count`, sent as one `aggregate`, for a plain query, one with a skip or a
limit, and one that fetches links. The number is the contract: it is the same
for every shape of the query."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.commands import AggregateLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Shelf(Document):
    label: str = ""


class Product(Document):
    name: str = ""
    price: int = 0
    shelf: Link[Shelf] | None = None


@pytest.fixture
async def sent():
    log = AggregateLog()
    async with scratch_database("count_shape", listeners=[log]) as database:
        await init_on(database, Shelf, Product)
        shelf = await Shelf(label="top").insert()
        await Product.insert_many(
            [Product(name=f"p{n}", price=n, shelf=shelf) for n in range(1, 8)]
        )
        log.clear()
        yield log


QUERIES = {
    "all": (lambda: Product.find_all(), 7),
    "a filter": (lambda: Product.find(Product.price > 3), 4),
    "a filter that matches nothing": (
        lambda: Product.find(Product.price > 99),
        0,
    ),
    "a skip": (lambda: Product.find_all().skip(2), 5),
    "a limit": (lambda: Product.find_all().limit(3), 3),
    "a limit over the rows": (lambda: Product.find_all().limit(30), 7),
    "a skip and a limit": (lambda: Product.find_all().skip(5).limit(4), 2),
    "a sort": (lambda: Product.find_all().sort("-price").limit(2), 2),
    "links": (lambda: Product.find(fetch_links=True), 7),
    "links and a filter": (
        lambda: Product.find(Product.price > 3, fetch_links=True),
        4,
    ),
    "links and a window": (
        lambda: Product.find(fetch_links=True).skip(1).limit(2),
        2,
    ),
}


@pytest.mark.parametrize("name", QUERIES)
async def test_the_number_is_the_rows_the_query_selects(sent, name):
    make, number = QUERIES[name]

    assert await make().count() == number


@pytest.mark.parametrize("name", QUERIES)
async def test_every_count_is_one_aggregate_that_ends_in_count(sent, name):
    make, _ = QUERIES[name]

    await make().count()

    assert len(sent.calls) == 1
    if name.startswith("links"):
        assert sent.calls[0].pipeline[-1] == {"$count": "count"}
        assert not any("$group" in stage for stage in sent.calls[0].pipeline)
    else:
        assert sent.calls[0].pipeline[-1] == {
            "$group": {"_id": 1, "n": {"$sum": 1}}
        }
    # the order does not change a number: no sort in any shape
    assert not any("$sort" in stage for stage in sent.calls[0].pipeline)

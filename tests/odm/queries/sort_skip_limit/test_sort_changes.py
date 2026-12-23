"""Changing the sort of a query: a repeated field, `merge=True`,
`clear_sort()`, the `sort=` argument of the find calls and a step that keeps
the query it was made from (docs/odm/find.md, "Changing the sort of a
query")."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import SortDirection
from tests.support.database import init

pytestmark = pytest.mark.feature

ASC = SortDirection.ASCENDING
DESC = SortDirection.DESCENDING


class Owner(Document):
    title: str = ""


class Item(Document):
    name: str = ""
    price: int = 0
    stock: int = 0
    full_name: str = Field("", alias="fn")
    owner: Link[Owner] | None = None


class Coded(Document):
    code: int = Field(alias="id")


class Inner(BaseModel):
    id: int = 0


class Holder(Document):
    inner: Inner = Inner()


@pytest.fixture
async def database():
    async with init(Owner, Item, Coded, Holder) as database:
        yield database


@pytest.fixture(params=["plain", "links"])
def links(request):
    return request.param == "links"


def resolve(given):
    """The model fields are read when the test runs (after the init)."""
    return [x() if callable(x) else x for x in given]


def keys_of(query):
    """The keys of the sort of a query, read from its pipeline."""
    for stage in query.to_pipeline():
        if "$sort" in stage:
            return [
                (name, ASC if way == 1 else DESC)
                for name, way in stage["$sort"].items()
            ]
    return []


def pairs(*texts):
    out = []
    for text in texts:
        if text.startswith("-"):
            out.append((text[1:], DESC))
        else:
            out.append((text.lstrip("+"), ASC))
    return out


async def fill_grid():
    for price, stock in [(1, 2), (1, 1), (2, 1), (2, 2)]:
        await Item(price=price, stock=stock).insert()


async def grid(query):
    return [(item.price, item.stock) for item in await query.to_list()]


# ---------------------------------------------- a repeat, no merge


@pytest.mark.parametrize(
    "first, second",
    [
        (["price"], ["-price"]),
        (["price"], ["price"]),
        (["-price"], ["-price"]),
        (["price", "stock"], ["-stock"]),
        (["fn"], [lambda: Item.full_name]),
        ([lambda: Item.id], ["-_id"]),
    ],
)
def test_a_repeat_across_calls_is_an_error(links, first, second, database):
    query = Item.find(fetch_links=links).sort(*resolve(first))
    before = keys_of(query)
    with pytest.raises(QueryError) as caught:
        query = query.sort(*resolve(second))
    text = str(caught.value)
    assert "clear_sort()" in text
    assert "merge=True" in text
    assert keys_of(query) == before


@pytest.mark.parametrize(
    "given",
    [
        ("price", "-price"),
        ("price", "price"),
        ("-price", "-price"),
        ("+price", "-price"),
        (lambda: Item.price, lambda: -Item.price),
        ([("price", 1)], "-price"),
        ([("price", 1), ("price", -1)],),
        ("stock", "price", ("price", 1)),
    ],
)
def test_a_repeat_inside_one_call_is_an_error(links, given, database):
    query = Item.find(fetch_links=links)
    with pytest.raises(QueryError) as caught:
        query = query.sort(*resolve(given))
    assert "'price'" in str(caught.value)
    assert keys_of(query) == []
    query = query.sort("z")
    with pytest.raises(QueryError):
        query = query.sort(*resolve(given), merge=True)
    assert keys_of(query) == pairs("z")


def test_the_repeat_error_names_both_directions(database):
    with pytest.raises(QueryError) as caught:
        Item.find().sort("price", "-stock", "-price")
    text = str(caught.value)
    assert "'price'" in text
    assert "ascending" in text
    assert "descending" in text


async def test_a_repeat_is_refused_at_the_call_not_at_the_read(
    links, database
):
    query = Item.find(fetch_links=links).sort("price")
    with pytest.raises(QueryError):
        query = query.sort("-price")
    # the refused call left the query as it was, so it still reads
    await Item(price=1).insert()
    assert len(await query.to_list()) == 1


# ------------------------------------------------------------ merge


@pytest.mark.parametrize(
    "before, call, after",
    [
        ([], ["price"], ["price"]),
        (["-created", "name"], ["new"], ["-created", "name", "new"]),
        (["-created", "name"], ["created"], ["name", "created"]),
        (["price", "stock"], ["price"], ["stock", "price"]),
        (["price"], ["-price"], ["-price"]),
        (["price", "stock", "c"], ["c", "price"], ["stock", "c", "price"]),
        (["price", "stock"], ["c", "-price"], ["stock", "c", "-price"]),
        (["price", "stock"], ["+price", ("stock", -1)], ["price", "-stock"]),
        (
            ["price", "stock"],
            [lambda: Item.price, lambda: -Item.stock],
            ["price", "-stock"],
        ),
        (["price", "stock"], [["stock", "-price"]], ["stock", "-price"]),
        (["price", "stock"], [[("stock", -1)]], ["price", "-stock"]),
    ],
)
def test_merge_appends_and_replaces(links, before, call, after, database):
    query = Item.find(fetch_links=links)
    if before:
        query = query.sort(*before)
    query = query.sort(*resolve(call), merge=True)
    assert keys_of(query) == pairs(*after)


def test_merge_after_clear_sort_is_a_plain_sort(links, database):
    query = Item.find(fetch_links=links).sort("price", "stock").clear_sort()
    query = query.sort("c", merge=True)
    assert keys_of(query) == pairs("c")


def test_merge_on_a_query_without_sort_works_as_without_merge(links, database):
    one = Item.find(fetch_links=links).sort("price", "-stock", merge=True)
    two = Item.find(fetch_links=links).sort("price", "-stock")
    assert keys_of(one) == keys_of(two) == pairs("price", "-stock")


async def test_merge_example_with_data(links, database):
    await fill_grid()
    query = Item.find(fetch_links=links).sort("price", "stock")
    assert await grid(query) == [(1, 1), (1, 2), (2, 1), (2, 2)]
    query = query.sort("price", merge=True)
    assert keys_of(query) == pairs("stock", "price")
    assert await grid(query) == [(1, 1), (2, 1), (1, 2), (2, 2)]
    query = query.sort("-price", merge=True)
    assert await grid(query) == [(2, 1), (1, 1), (2, 2), (1, 2)]


async def test_clear_sort_then_a_new_sort_with_data(links, database):
    await fill_grid()
    query = Item.find(fetch_links=links).sort("price", "-stock")
    assert await grid(query) == [(1, 2), (1, 1), (2, 2), (2, 1)]
    query = query.clear_sort().sort("-price", "stock")
    assert await grid(query) == [(2, 1), (2, 2), (1, 1), (1, 2)]


async def test_both_reads_give_the_same_result(database):
    await fill_grid()
    for call in (("price", "-stock"), ("-price", "stock"), ("stock", "price")):
        plain = Item.find().sort(*call)
        piped = Item.find(fetch_links=True).sort(*call)
        assert await grid(plain) == await grid(piped)


# ------------------------------------------------- sort= of find calls


def test_the_sort_parameter_of_the_find_calls(links, database):
    assert keys_of(Item.find(sort="-price", fetch_links=links)) == pairs(
        "-price"
    )
    assert keys_of(
        Item.find_many(sort=[("price", -1)], fetch_links=links)
    ) == pairs("-price")
    assert keys_of(Item.find_all(sort="price")) == pairs("price")
    assert keys_of(Item.find(sort=None, fetch_links=links)) == []
    assert keys_of(Item.find(sort=[("price", 1), "-stock"])) == pairs(
        "price", "-stock"
    )


def test_the_sort_parameter_on_a_query_that_has_a_sort(links, database):
    query = Item.find(sort="price", fetch_links=links)
    with pytest.raises(QueryError):
        query = query.find(sort="-price")
    assert keys_of(query) == pairs("price")
    with pytest.raises(QueryError):
        query = query.sort("price")
    query = query.find(sort="stock")
    assert keys_of(query) == pairs("price", "stock")
    query = query.sort("price", merge=True)
    assert keys_of(query) == pairs("stock", "price")


def test_one_key_sort_parameter_then_merge(links, database):
    query = Item.find(sort="price", fetch_links=links)
    query = query.sort("price", merge=True)
    assert keys_of(query) == pairs("price")


def test_a_repeat_inside_the_sort_parameter_is_an_error(links, database):
    with pytest.raises(QueryError):
        Item.find(sort=[("price", 1), ("price", -1)], fetch_links=links)
    with pytest.raises(QueryError):
        Item.find_all(sort=[("price", 1), "price"])


# ------------------------------------------------------- clear_sort


def test_clear_sort(links, database):
    query = Item.find(fetch_links=links).sort("price", "-stock")
    query = query.clear_sort()
    assert keys_of(query) == []
    query = query.clear_sort()
    assert keys_of(query) == []


async def test_clear_sort_keeps_skip_limit_and_the_filter(links, database):
    for number in range(20):
        await Item(price=number).insert()
    query = (
        Item.find(Item.price >= 5, fetch_links=links)
        .sort("-price")
        .skip(2)
        .limit(4)
    )
    assert [i.price for i in await query.to_list()] == [17, 16, 15, 14]
    query = query.clear_sort()
    stages = [next(iter(stage)) for stage in query.to_pipeline()]
    assert stages[0] == "$match"
    assert stages[1:3] == ["$skip", "$limit"]
    got = await query.to_list()
    assert len(got) == 4
    assert all(item.price >= 5 for item in got)
    query = query.sort("price")
    assert [i.price for i in await query.to_list()] == [7, 8, 9, 10]


def test_clear_sort_of_a_sort_given_as_a_parameter(links, database):
    query = Item.find(sort="price", fetch_links=links)
    query = query.clear_sort()
    assert keys_of(query) == []
    query = query.clear_sort().sort("-stock")
    assert keys_of(query) == pairs("-stock")


def test_clear_sort_then_a_sort_gives_exactly_that_sort(links, database):
    query = Item.find(fetch_links=links).sort("price", "-stock")
    query = query.clear_sort().sort("-created")
    assert keys_of(query) == pairs("-created")


def test_a_step_keeps_the_keys_of_the_query_it_was_made_from(links, database):
    query = Item.find(fetch_links=links).sort("price", "-stock")
    cleared = query.clear_sort()
    assert keys_of(query) == pairs("price", "-stock")
    assert keys_of(cleared) == []
    more = query.sort("c")
    again = more.clear_sort().sort("z")
    assert keys_of(more) == pairs("price", "-stock", "c")
    assert keys_of(again) == pairs("z")


def test_a_cleared_query_reads_without_a_sort_stage(database):
    query = Item.find(fetch_links=True).sort("price", "-stock")
    assert any("$sort" in stage for stage in query.to_pipeline())
    query = query.clear_sort()
    assert not any("$sort" in stage for stage in query.to_pipeline())

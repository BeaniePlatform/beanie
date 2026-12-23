"""The keys of a sort: every form a key can take, a bad key, the text `id`
and the id stored as `_id` (docs/odm/find.md, "Sorting, skipping and
limiting"), in the plain read and in the read with `fetch_links=True`.
A field stored under the name `id` (an alias) waits for the finding F-alias-id:
the row cannot be read back."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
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


class Inner(BaseModel):
    id: int = 0


class Holder(Document):
    inner: Inner = Inner()


@pytest.fixture
async def database():
    async with init(Owner, Item, Holder) as database:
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


@pytest.mark.parametrize(
    "given, expected",
    [
        (("price",), ["price"]),
        (("+price",), ["price"]),
        (("-price",), ["-price"]),
        (("price", "-stock"), ["price", "-stock"]),
        ((lambda: Item.price,), ["price"]),
        ((lambda: -Item.price,), ["-price"]),
        ((lambda: +Item.price,), ["price"]),
        ((("price", 1),), ["price"]),
        ((("price", -1),), ["-price"]),
        ((("price", ASC),), ["price"]),
        ((("price", DESC),), ["-price"]),
        (([("price", 1), "-stock"],), ["price", "-stock"]),
        ((["price", ("stock", -1)],), ["price", "-stock"]),
        (("c", ["price", "-stock"]), ["c", "price", "-stock"]),
        ((["price", "-stock"],), ["price", "-stock"]),
        ((lambda: Item.full_name,), ["fn"]),
        (("fn",), ["fn"]),
        (("full_name",), ["full_name"]),
        ((lambda: Item.id,), ["_id"]),
        ((lambda: -Item.id,), ["-_id"]),
        (("_id",), ["_id"]),
        (("-_id",), ["-_id"]),
        (("owner.id",), ["owner.id"]),
        (("Id",), ["Id"]),
        (("ids",), ["ids"]),
    ],
)
def test_keys_a_call_can_hold(links, given, expected, database):
    query = Item.find(fetch_links=links)
    query = query.sort(*resolve(given))
    assert keys_of(query) == pairs(*expected)


async def test_aliased_field_sorts_by_its_stored_name(links, database):
    for number, name in [(1, "c"), (2, "a"), (3, "b")]:
        await Item(price=number, full_name=name).insert()
    query = Item.find(fetch_links=links).sort(Item.full_name)
    assert [item.price for item in await query.to_list()] == [2, 3, 1]


@pytest.mark.parametrize(
    "bad",
    [
        ("price",),
        ("price", 1, 2),
        ("price", 5),
        ("price", "asc"),
        ("price", True),
        ("price", False),
        ("price", None),
        ("price", 0),
        (),
        "",
        "-",
        "+",
        ("", 1),
        ("-", 1),
        (5, 1),
        5,
        1.5,
        {"price": 1},
        b"price",
        True,
        [["price"]],
        [("price", 5)],
        None,
        [None],
        ["price", None],
    ],
)
def test_a_bad_key_is_an_error_at_the_call(links, bad, database):
    query = Item.find(fetch_links=links).sort("z")
    with pytest.raises(QueryError) as caught:
        query = query.sort("-stock", bad)
    assert isinstance(caught.value, BeanieError)
    assert keys_of(query) == pairs("z")
    with pytest.raises(QueryError):
        query = query.sort(bad, merge=True)
    assert keys_of(query) == pairs("z")


@pytest.mark.parametrize(
    "given",
    [(), (None,), ([],), ([None],), ("price", None), (["price", None],)],
)
def test_none_and_a_call_with_no_keys_are_errors(links, given, database):
    query = Item.find(fetch_links=links)
    with pytest.raises(QueryError) as caught:
        query = query.sort(*given)
    assert "allowed" in str(caught.value)
    assert keys_of(query) == []
    query = query.sort("z")
    with pytest.raises(QueryError):
        query = query.sort(*given, merge=True)
    assert keys_of(query) == pairs("z")


def test_an_empty_list_next_to_a_good_key_adds_that_key(links, database):
    query = Item.find(fetch_links=links)
    query = query.sort("price", [])
    assert keys_of(query) == pairs("price")
    query = query.sort([], "-stock")
    assert keys_of(query) == pairs("price", "-stock")


def test_merge_with_no_keys_is_an_error(links, database):
    query = Item.find(fetch_links=links).sort("z")
    with pytest.raises(QueryError):
        query = query.sort(merge=True)
    with pytest.raises(QueryError):
        query = query.sort(None, merge=True)
    assert keys_of(query) == pairs("z")


def test_the_sort_parameter_none_is_no_sort_and_an_empty_list_is_an_error(
    links, database
):
    assert keys_of(Item.find(sort=None, fetch_links=links)) == []
    assert keys_of(Item.find(fetch_links=links)) == []
    with pytest.raises(QueryError):
        Item.find(sort=[], fetch_links=links)
    with pytest.raises(QueryError):
        Item.find_all(sort=[None])


def test_a_list_repeat_and_merge_with_a_list(links, database):
    query = Item.find(fetch_links=links)
    with pytest.raises(QueryError):
        query = query.sort(["price", "-price"])
    query = query.sort(["price", "stock"])
    with pytest.raises(QueryError):
        query = query.sort(["c", "price"])
    assert keys_of(query) == pairs("price", "stock")
    query = query.sort(["stock", "-price"], merge=True)
    assert keys_of(query) == pairs("stock", "-price")


def test_a_bad_key_error_names_the_key_and_what_is_allowed(database):
    with pytest.raises(QueryError) as caught:
        Item.find().sort(("price", 5))
    assert "('price', 5)" in str(caught.value)
    assert "-1" in str(caught.value)
    with pytest.raises(QueryError) as caught:
        Item.find().sort(("price", "asc"))
    assert "('price', 'asc')" in str(caught.value)
    with pytest.raises(QueryError) as caught:
        Item.find().sort(7)
    assert "int" in str(caught.value)


def test_a_bad_key_on_a_new_query_leaves_it_without_a_sort(links, database):
    query = Item.find(fetch_links=links)
    with pytest.raises(QueryError):
        query = query.sort("price", ("stock", 9))
    assert keys_of(query) == []


# ------------------------------------------------------- the text "id"


@pytest.mark.parametrize(
    "given",
    ["id", "-id", "+id", ("id", 1), ("id", -1), ["id"], [("id", 1)]],
)
def test_the_text_id_is_an_error(links, given, database):
    query = Item.find(fetch_links=links).sort("name")
    with pytest.raises(QueryError) as caught:
        query = query.sort(given)
    assert "_id" in str(caught.value)
    assert keys_of(query) == pairs("name")
    with pytest.raises(QueryError):
        query = query.sort(given, merge=True)
    assert keys_of(query) == pairs("name")


def test_the_text_id_next_to_good_keys_adds_none_of_them(links, database):
    query = Item.find(fetch_links=links)
    with pytest.raises(QueryError):
        query = query.sort("name", "id")
    assert keys_of(query) == []


def test_the_text_id_in_the_sort_parameter_is_an_error(links, database):
    with pytest.raises(QueryError):
        Item.find(sort="id", fetch_links=links)
    with pytest.raises(QueryError):
        Item.find_many(sort=[("id", 1)], fetch_links=links)
    with pytest.raises(QueryError):
        Item.find_all(sort="-id")


async def test_the_id_is_sorted_by_underscore_id_or_the_model_field(
    links, database
):
    inserted = [await Item(price=n).insert() for n in range(3)]
    expected = [item.id for item in inserted]
    for key in ("_id", Item.id):
        got = await Item.find(fetch_links=links).sort(key).to_list()
        assert [item.id for item in got] == expected
    for key in ("-_id", -Item.id):
        got = await Item.find(fetch_links=links).sort(key).to_list()
        assert [item.id for item in got] == expected[::-1]


async def test_only_the_top_level_name_id_is_checked(links, database):
    for number in (2, 3, 1):
        await Holder(inner=Inner(id=number)).insert()
    query = Holder.find(fetch_links=links).sort("inner.id")
    assert [h.inner.id for h in await query.to_list()] == [1, 2, 3]
    query = Holder.find(fetch_links=links).sort("-inner.id")
    assert [h.inner.id for h in await query.to_list()] == [3, 2, 1]

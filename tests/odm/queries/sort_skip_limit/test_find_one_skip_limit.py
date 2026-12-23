"""The skip and the limit of `find_one` (docs/odm/find.md, "`find_one(sort=...)`
follows the same rules"): a skip is checked as `find()` checks it, with the
same text and a hint, when the query is built. `find_one` reads one row, so a
`limit` is refused with a hint instead of being ignored."""

import inspect
from typing import get_args

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str = ""
    price: int = 0


@pytest.fixture
async def database():
    async with init(Item) as database:
        for price, name in enumerate("abcde", start=1):
            await Item(name=name, price=price).insert()
        yield database


class Weight:
    pass


@pytest.mark.parametrize("skip", ["x", -1, 1.5, True, Weight])
def test_a_wrong_skip_is_refused_when_find_one_is_built(database, skip):
    with pytest.raises(QueryError) as caught:
        Item.find_one(Item.price > 0, skip=skip)

    assert "skip() takes" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("skip", ["x", -1, 1.5, True])
def test_find_one_and_find_many_refuse_a_skip_with_one_text(database, skip):
    with pytest.raises(QueryError) as many:
        Item.find(Item.price > 0, skip=skip)
    with pytest.raises(QueryError) as one:
        Item.find_one(Item.price > 0, skip=skip)

    assert str(one.value) == str(many.value)
    assert one.value.beanie_hint == many.value.beanie_hint


def test_a_wrong_skip_of_a_find_one_step_of_a_query_is_refused(database):
    with pytest.raises(QueryError):
        Item.find_one(Item.price > 0).find_one(skip="x")


async def test_a_skip_picks_the_row_after_the_ones_passed_over(database):
    row = await Item.find_one(Item.price > 0, sort="price", skip=2)

    assert row.name == "c"


@pytest.mark.parametrize("limit", [1, 3, 0, -1, "x"])
def test_find_one_refuses_a_limit_with_a_hint(database, limit):
    with pytest.raises(QueryError) as caught:
        Item.find_one(Item.price > 0, limit=limit)

    assert "find_one()" in str(caught.value)
    assert "limit" in str(caught.value)
    assert "find(" in caught.value.beanie_hint


def test_a_find_one_step_of_a_query_refuses_a_limit_too(database):
    with pytest.raises(QueryError):
        Item.find_one(Item.price > 0).find_one(limit=2)


def test_a_limit_that_is_none_is_not_given(database):
    assert Item.find_one(Item.price > 0, limit=None) is not None


def _option_names(call) -> set[str]:
    annotation = inspect.signature(call).parameters["options"].annotation
    return set(get_args(annotation)[0].__annotations__)


def test_the_typed_options_of_find_one_have_no_limit(database):
    for call in (Item.find_one, Item.find_one(Item.price > 0).find_one):
        names = _option_names(call)
        assert {"skip", "sort", "fetch_links"} <= names
        assert "limit" not in names


def test_the_typed_options_of_find_still_have_the_limit(database):
    assert "limit" in _option_names(Item.find)

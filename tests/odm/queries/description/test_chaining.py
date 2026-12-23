"""`find()`, `find_many()` and `find_one()` on a query add criteria to it and
keep every setting the call does not name; a named setting changes, and a
named `False` switches it off (docs/odm/find.md, "Chaining `find`")."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Entry(Document):
    name: str = ""
    number: int = 0


class EntryView(BaseModel):
    name: str = ""


class Basket(Document):
    items: list[Link[Entry]] = []


@pytest.fixture
async def database():
    async with init(Entry, Basket) as database:
        yield database


@pytest.fixture
async def basket(database):
    entry = await Entry(name="a", number=1).insert()
    await Basket(items=[entry]).insert()


def stage_names(query):
    return [next(iter(stage)) for stage in query.to_pipeline()]


def test_find_keeps_the_settings_already_set(database):
    chained = Basket.find(
        fetch_links=True,
        ignore_cache=True,
        nesting_depth=1,
        nesting_depths_per_field={"items": 2},
    ).find({"x": 1})

    at_once = Basket.find(
        {"x": 1},
        fetch_links=True,
        ignore_cache=True,
        nesting_depth=1,
        nesting_depths_per_field={"items": 2},
    )

    assert chained.ignore_cache is True
    assert "$lookup" in stage_names(chained)
    assert chained.to_pipeline() == at_once.to_pipeline()


def test_find_many_keeps_the_settings_already_set(database):
    chained = Basket.find(
        fetch_links=True, ignore_cache=True, nesting_depth=1
    ).find_many({"x": 1})

    at_once = Basket.find(
        {"x": 1}, fetch_links=True, ignore_cache=True, nesting_depth=1
    )

    assert chained.ignore_cache is True
    assert chained.to_pipeline() == at_once.to_pipeline()


async def test_find_one_keeps_the_settings_already_set(basket):
    query = Basket.find_one(fetch_links=True, ignore_cache=True).find_one(
        {"items": {"$exists": True}}
    )

    found = await query

    assert query.ignore_cache is True
    assert isinstance(found.items[0], Entry)


async def test_a_named_false_switches_the_setting_off(basket):
    query = Basket.find(fetch_links=True, ignore_cache=True).find(
        fetch_links=False, ignore_cache=False, nesting_depth=3
    )
    one = Basket.find_one(fetch_links=True, ignore_cache=True).find_one(
        fetch_links=False, ignore_cache=False
    )
    many = Basket.find(fetch_links=True).find_many(fetch_links=False)

    assert query.ignore_cache is False
    assert "$lookup" not in stage_names(query)
    assert "$lookup" not in stage_names(many)
    assert one.ignore_cache is False
    assert not isinstance((await one).items[0], Entry)


def test_the_chain_keeps_skip_limit_sort_and_projection_too(database):
    query = (
        Entry.find()
        .sort("number")
        .skip(1)
        .limit(2)
        .project(EntryView)
        .find({"x": 1})
    )

    assert stage_names(query) == [
        "$match",
        "$sort",
        "$skip",
        "$limit",
        "$project",
    ]
    again = query.find(skip=3, limit=4)
    assert {"$skip": 3} in again.to_pipeline()
    assert {"$limit": 4} in again.to_pipeline()
    assert again.to_pipeline()[-1] == {"$project": {"name": 1}}

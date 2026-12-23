"""`skip(n)` and `limit(n)`: zero or None leaves the value unset, a negative
number, a text, a float, True or a class is a `QueryError` at the call that
leaves the query as it was, and the `clear_*` methods clear one setting each
(docs/odm/find.md, "Sorting, skipping and limiting")."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Entry(Document):
    number: int = 0


class EntryView(BaseModel):
    number: int = 0


@pytest.fixture
async def database():
    async with init(Entry) as database:
        yield database


def cut_of(query):
    """The (limit, skip) of a query, read from its pipeline."""
    limit = skip = 0
    for stage in query.to_pipeline():
        skip = stage.get("$skip", skip)
        limit = stage.get("$limit", limit)
    return limit, skip


async def add_entries(count: int) -> None:
    await Entry.insert_many([Entry(number=n) for n in range(count)])


# 136: a negative limit or skip raises at the call


@pytest.mark.parametrize("name", ["limit", "skip"])
def test_negative_number_raises_at_the_call(name, database):
    query = Entry.find()
    with pytest.raises(QueryError) as caught:
        getattr(query, name)(-5)
    assert name in str(caught.value)
    assert "-5" in str(caught.value)
    assert isinstance(caught.value, ValueError)


@pytest.mark.parametrize("name", ["limit", "skip"])
async def test_zero_none_and_positive_numbers_still_work(name, database):
    await add_entries(4)
    query = Entry.find().sort("number")
    query = getattr(query, name)(0)
    query = getattr(query, name)(None)
    query = getattr(query, name)(2)
    expected = [0, 1] if name == "limit" else [2, 3]
    assert [d.number for d in await query.to_list()] == expected


async def test_a_refused_number_leaves_the_query_as_it_was(database):
    await add_entries(3)
    query = Entry.find().limit(2)
    with pytest.raises(QueryError):
        query = query.limit(-1)
    assert cut_of(query) == (2, 0)


# ------------------------------------------------------ negative numbers


def test_negative_cap_raises_and_names_the_method_and_number(database):
    with pytest.raises(QueryError) as info:
        Entry.find().limit(-5)
    text = str(info.value)
    assert "limit" in text
    assert "-5" in text


def test_negative_skip_raises_and_names_the_method_and_number(database):
    with pytest.raises(QueryError) as info:
        Entry.find().skip(-1)
    text = str(info.value)
    assert "skip" in text
    assert "-1" in text


def test_the_error_is_a_beanie_error(database):
    with pytest.raises(BeanieError):
        Entry.find().limit(-1)
    with pytest.raises(BeanieError):
        Entry.find().skip(-1)


def test_a_refused_cap_leaves_the_query_as_it_was(database):
    query = Entry.find().limit(3)
    with pytest.raises(QueryError):
        query = query.limit(-2)
    assert cut_of(query) == (3, 0)


def test_a_refused_skip_leaves_the_query_as_it_was(database):
    query = Entry.find().skip(3)
    with pytest.raises(QueryError):
        query = query.skip(-2)
    assert cut_of(query) == (0, 3)


def test_a_refused_call_on_a_new_query_stores_nothing(database):
    query = Entry.find()
    with pytest.raises(QueryError):
        query = query.limit(-1)
    with pytest.raises(QueryError):
        query = query.skip(-1)
    assert cut_of(query) == (0, 0)


def test_find_refuses_a_negative_limit(database):
    with pytest.raises(QueryError):
        Entry.find(limit=-1)


def test_find_refuses_a_negative_skip(database):
    with pytest.raises(QueryError):
        Entry.find(skip=-1)


def test_find_many_refuses_a_negative_skip(database):
    with pytest.raises(QueryError):
        Entry.find_many(skip=-1)


def test_find_many_refuses_a_negative_limit(database):
    with pytest.raises(QueryError):
        Entry.find_many(limit=-1)


# ------------------------------------------------------ not a whole number

NOT_WHOLE: list[Any] = ["3", "", 1.5, 2.0, True, False, [3], Entry]


@pytest.mark.parametrize("bad", NOT_WHOLE)
def test_limit_refuses_what_is_not_a_whole_number(bad, database):
    with pytest.raises(QueryError) as info:
        Entry.find().limit(bad)
    assert "limit" in str(info.value)


@pytest.mark.parametrize("bad", NOT_WHOLE)
def test_skip_refuses_what_is_not_a_whole_number(bad, database):
    with pytest.raises(QueryError) as info:
        Entry.find().skip(bad)
    assert "skip" in str(info.value)


def test_the_error_shows_the_refused_value(database):
    bad_text: Any = "three"
    bad_float: Any = 1.5
    with pytest.raises(QueryError) as info:
        Entry.find().limit(bad_text)
    assert "three" in str(info.value)
    with pytest.raises(QueryError) as info:
        Entry.find().skip(bad_float)
    assert "1.5" in str(info.value)


def test_the_error_tells_how_to_leave_the_value_unset(database):
    bad: Any = "3"
    with pytest.raises(QueryError) as info:
        Entry.find().limit(bad)
    assert "None" in str(info.value)
    assert "0" in str(info.value)
    with pytest.raises(QueryError) as info:
        Entry.find().skip(bad)
    assert "None" in str(info.value)


def test_a_class_gets_the_projection_model_hint(database):
    bad: Any = Entry
    with pytest.raises(QueryError) as info:
        Entry.find().limit(bad)
    assert "projection_model" in str(info.value)
    with pytest.raises(QueryError) as info:
        Entry.find().skip(bad)
    assert "projection_model" in str(info.value)


@pytest.mark.parametrize("bad", NOT_WHOLE)
def test_a_refused_value_stores_nothing(bad, database):
    query = Entry.find().limit(3).skip(2)
    with pytest.raises(QueryError):
        query = query.limit(bad)
    with pytest.raises(QueryError):
        query = query.skip(bad)
    assert cut_of(query) == (3, 2)


def test_find_refuses_a_value_that_is_not_a_whole_number(database):
    bad: Any = "3"
    with pytest.raises(QueryError):
        Entry.find(limit=bad)
    with pytest.raises(QueryError):
        Entry.find_many(skip=bad)


def test_the_new_error_is_a_beanie_error(database):
    bad: Any = 1.5
    with pytest.raises(BeanieError):
        Entry.find().limit(bad)
    with pytest.raises(BeanieError):
        Entry.find().skip(bad)


@pytest.mark.parametrize(
    "name, stage", [("skip", "$skip"), ("limit", "$limit")]
)
def test_a_skip_or_a_limit_of_exactly_one_is_in_the_pipeline(
    database, name, stage
):
    query = getattr(Entry.find().sort("number"), name)(1)
    assert {stage: 1} in query.to_pipeline()


def test_zero_is_allowed_for_both(database):
    query = Entry.find().limit(0).skip(0)
    assert cut_of(query) == (0, 0)


def test_chained_calls_still_return_the_same_query(database):
    query = Entry.find()
    query = query.limit(2)
    query = query.skip(2)
    query = query.limit(None)
    query = query.skip(None)


def test_none_clears_skip_limit_and_projection(database):
    query = Entry.find().skip(2).limit(3).project(EntryView)
    query = query.skip(None).limit(None).project(None)

    assert cut_of(query) == (0, 0)
    assert query.to_pipeline() == Entry.find().to_pipeline()


def test_the_clear_methods_of_a_find_many(database):
    query = Entry.find().sort("number").skip(2).limit(3).project(EntryView)
    cleared = query.clear_skip().clear_limit().clear_projection().clear_sort()

    assert cleared is not query
    assert cut_of(query) == (3, 2)
    assert cut_of(cleared) == (0, 0)
    assert cleared.to_pipeline() == Entry.find().to_pipeline()


def test_the_clear_methods_of_a_find_one(database):
    query = Entry.find_one().project(EntryView)

    assert query.clear_projection() is not query
    assert query.project(None) is not query


async def test_a_cleared_query_reads_everything(database):
    await add_entries(3)
    query = Entry.find().sort("number").skip(1).limit(1)
    assert len(await query.to_list()) == 1

    query = query.clear_skip().clear_limit()

    assert len(await query.to_list()) == 3


@pytest.mark.parametrize("value", ["3", 1.5, True, [1], EntryView])
def test_a_non_number_raises_at_the_call(database, value):
    with pytest.raises(QueryError):
        Entry.find().skip(value)
    with pytest.raises(QueryError):
        Entry.find().limit(value)
    with pytest.raises(QueryError):
        Entry.find_all(limit=value)


# every way a user gives a sort, a skip or a limit: they are the query's own
# cut, never a driver argument, so no read refuses one of them as a clash


@pytest.mark.parametrize(
    "build",
    [
        lambda: Entry.find(sort="number", skip=1, limit=2),
        lambda: Entry.find_many(sort="number").skip(1).limit(2),
        lambda: Entry.find().sort("number").skip(1).limit(2),
        lambda: Entry.find_all(sort="number", skip=1, limit=2),
        lambda: Entry.find(Entry.number >= 0).sort("number").skip(1).limit(2),
    ],
)
async def test_every_public_way_to_cut_a_query_reads_without_a_clash(
    database, build
):
    await add_entries(5)
    query = build()
    assert [row.number for row in await query.to_list()] == [1, 2]
    assert await query.count() == 2
    assert await query.exists() is True
    assert (await query.first_or_none()).number == 1
    assert await query.skip(5).exists() is False

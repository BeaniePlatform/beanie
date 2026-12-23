"""Several operators in one update (docs/odm/update.md, "Several operators in
one update"): expressions of the same operator are merged field by field and
the last one wins when two touch the same field. `update_query` is the update
as it is sent."""

import pytest

from beanie import Document
from beanie.operators import Inc, Max, Push, Set, Unset
from tests.support.database import init
from tests.support.discard import discard

pytestmark = pytest.mark.unit


class Counter(Document):
    views: int = 0
    likes: int = 0
    shares: int = 0
    tags: list[str] = []


@pytest.fixture
async def database():
    async with init(Counter) as database:
        yield database


def query_of(*expressions):
    return discard(Counter.find_all().update(*expressions)).update_query


def test_two_sets_are_merged(database):
    assert query_of(Set({Counter.views: 1}), Set({Counter.likes: 2})) == {
        "$set": {"views": 1, "likes": 2}
    }


def test_two_incs_are_merged(database):
    assert query_of(Inc({Counter.views: 1}), Inc({Counter.likes: 2})) == {
        "$inc": {"views": 1, "likes": 2}
    }


def test_different_operators_stay_apart(database):
    assert query_of(Set({Counter.views: 1}), Inc({Counter.likes: 2})) == {
        "$set": {"views": 1},
        "$inc": {"likes": 2},
    }


def test_the_same_field_twice_the_last_one_wins(database):
    assert query_of(Set({Counter.views: 1}), Set({Counter.views: 5})) == {
        "$set": {"views": 5}
    }


def test_plain_dicts_are_merged_too(database):
    assert query_of({"$set": {"views": 1}}, {"$set": {"likes": 2}}) == {
        "$set": {"views": 1, "likes": 2}
    }


def test_three_expressions_of_two_operators(database):
    result = query_of(
        Set({Counter.views: 1}),
        Max({Counter.shares: 9}),
        Set({Counter.likes: 2}),
    )
    assert result == {"$set": {"views": 1, "likes": 2}, "$max": {"shares": 9}}


def test_unset_and_push_merge(database):
    assert query_of(
        Unset({Counter.views: ""}), Unset({Counter.likes: ""})
    ) == {"$unset": {"views": "", "likes": ""}}
    assert query_of(Push({Counter.tags: "x"}), Push({Counter.shares: 1})) == {
        "$push": {"tags": "x", "shares": 1}
    }


def test_chained_update_calls_add_to_the_update(database):
    query = discard(
        Counter.find_all()
        .update(Set({Counter.views: 1}))
        .update(Set({Counter.likes: 2}))
        .update(Max({Counter.shares: 9}))
    )
    assert query.update_query == {
        "$set": {"views": 1, "likes": 2},
        "$max": {"shares": 9},
    }


def test_a_step_of_an_update_keeps_the_update(database):
    query = discard(
        Counter.find_many(Counter.views == 1).update(Set({Counter.views: 10}))
    )
    step = discard(query.update(Max({Counter.views: 10})))

    assert query.update_query == {"$set": {"views": 10}}
    assert step.update_query == {"$max": {"views": 10}, "$set": {"views": 10}}
    assert step is not query


async def test_both_sets_reach_the_database(database):
    await Counter().insert()
    await Counter.find_all().update(
        Set({Counter.views: 1}), Set({Counter.likes: 2})
    )
    stored = await Counter.find_one()
    assert (stored.views, stored.likes) == (1, 2)

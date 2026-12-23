"""A query is a description that never changes: a step of the chain returns a
NEW query and leaves the one it was called on as it was; a step called alone
does nothing; the write queries made from a find do not change it; one query
can be shared by tasks and threads (docs/odm/find.md, "A step returns a new
query")."""

import asyncio
import copy
import threading
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.operators import Set
from beanie.queries import (
    AggregationQuery,
    FindMany,
    FindOne,
    UpdateResponse,
)
from tests.support.database import init
from tests.support.discard import discard

pytestmark = pytest.mark.feature

ROWS = 8


class Item(Document):
    rank: int
    tag: str = "a"


class CachedItem(Document):
    rank: int

    class Settings:
        use_cache = True


class SoftItem(Document):
    rank: int

    class Settings:
        use_soft_delete = True


class ItemView(BaseModel):
    rank: int


@pytest.fixture
async def database():
    async with init(Item, CachedItem, SoftItem) as database:
        await Item.insert_many([Item(rank=i) for i in range(ROWS)])
        await CachedItem.insert_many([CachedItem(rank=i) for i in range(ROWS)])
        await SoftItem.insert_many([SoftItem(rank=i) for i in range(ROWS)])
        yield database


@pytest.fixture
async def session(cli):
    async with cli.start_session() as session:
        yield session


def snapshot(query: Any) -> dict[str, Any]:
    """What a query holds, copied one level deep, to show a change in place."""
    return {
        name: copy.copy(value) if isinstance(value, dict | list) else value
        for name, value in vars(query).items()
    }


def many() -> FindMany[Item]:
    """A find with a filter, a sort, a skip and a limit: every clear step and
    every setter has something to change."""
    return Item.find({"rank": {"$gte": 0}}).sort("rank").skip(1).limit(4)


def one() -> FindOne[Item]:
    return Item.find_one({"rank": 1})


def aggregation() -> AggregationQuery:
    return (
        Item.find()
        .aggregate([{"$match": {"rank": {"$gte": 0}}}])
        .sort("rank")
        .skip(1)
        .limit(4)
    )


# ------------------------------------------------ a step gives a new query

FIND_MANY_STEPS: dict[str, Callable[..., Any]] = {
    "find": lambda q, s: q.find({"tag": "a"}),
    "find_many": lambda q, s: q.find_many({"tag": "a"}, limit=2),
    "sort": lambda q, s: q.sort("-tag"),
    "clear_sort": lambda q, s: q.clear_sort(),
    "skip": lambda q, s: q.skip(3),
    "clear_skip": lambda q, s: q.clear_skip(),
    "limit": lambda q, s: q.limit(2),
    "clear_limit": lambda q, s: q.clear_limit(),
    "project": lambda q, s: q.project(ItemView),
    "clear_projection": lambda q, s: q.project(ItemView).clear_projection(),
    "set_session": lambda q, s: q.set_session(s),
}


@pytest.mark.parametrize("name", sorted(FIND_MANY_STEPS))
def test_a_step_of_find_many_gives_a_new_query_and_keeps_the_receiver(
    database, session, name
):
    query = many()
    before = (query.get_filter_query(), query.to_pipeline())

    result = FIND_MANY_STEPS[name](query, session)

    assert result is not query
    assert isinstance(result, FindMany)
    assert (query.get_filter_query(), query.to_pipeline()) == before
    assert query.session is None


FIND_ONE_STEPS: dict[str, Callable[..., Any]] = {
    "find_one": lambda q, s: q.find_one({"tag": "a"}),
    "project": lambda q, s: q.project(ItemView),
    "set_session": lambda q, s: q.set_session(s),
}


@pytest.mark.parametrize("name", sorted(FIND_ONE_STEPS))
def test_a_step_of_find_one_gives_a_new_query_and_keeps_the_receiver(
    database, session, name
):
    query = one()
    before = query.get_filter_query()

    result = FIND_ONE_STEPS[name](query, session)

    assert result is not query
    assert isinstance(result, FindOne)
    assert query.get_filter_query() == before
    assert query.session is None


AGGREGATION_STEPS: dict[str, Callable[..., Any]] = {
    "sort": lambda q, s: q.sort("-tag"),
    "clear_sort": lambda q, s: q.clear_sort(),
    "skip": lambda q, s: q.skip(3),
    "clear_skip": lambda q, s: q.clear_skip(),
    "limit": lambda q, s: q.limit(2),
    "clear_limit": lambda q, s: q.clear_limit(),
    "set_session": lambda q, s: q.set_session(s),
}


@pytest.mark.parametrize("name", sorted(AGGREGATION_STEPS))
def test_a_step_of_an_aggregation_gives_a_new_query_and_keeps_the_receiver(
    database, session, name
):
    query = aggregation()
    before = query.get_aggregation_pipeline()

    result = AGGREGATION_STEPS[name](query, session)

    assert result is not query
    assert isinstance(result, AggregationQuery)
    assert query.get_aggregation_pipeline() == before
    assert query.session is None


# --------------------------------------------- a step alone changes nothing


async def test_a_step_called_alone_does_not_limit_the_query(database):
    query = Item.find().sort("rank")
    query.limit(5)
    query.skip(2)
    query.find({"rank": {"$gt": 100}})

    assert len(await query.to_list()) == ROWS


async def test_the_limit_given_to_the_next_step_is_the_one_that_applies(
    database,
):
    query = Item.find().sort("rank")

    assert [i.rank for i in await query.limit(3).to_list()] == [0, 1, 2]
    assert [i.rank for i in await query.limit(2).to_list()] == [0, 1]
    assert [i.rank for i in await query.limit(5).limit(1).to_list()] == [0]
    assert len(await query.to_list()) == ROWS


# ------------------------- the queries made from a query do not change it


def test_an_update_made_by_a_find_does_not_give_its_session_to_the_find(
    database, session
):
    query = many()
    update = discard(query.update(Set({Item.tag: "x"}), session=session))

    assert update.session is session
    assert query.session is None


def test_an_upsert_made_by_a_find_does_not_give_its_session_to_the_find(
    database, session
):
    query = Item.find({"rank": 1})
    discard(
        query.upsert(
            Set({Item.tag: "x"}), on_insert=Item(rank=1), session=session
        )
    )

    assert query.session is None


def test_a_delete_made_by_a_find_does_not_give_its_session_to_the_find(
    database, session
):
    query = many()
    delete = discard(query.delete(session=session))

    assert delete.session is session
    assert query.session is None


def test_the_write_of_a_find_one_does_not_give_its_session_to_the_find(
    database, session
):
    query = one()

    assert discard(query.update(Set({Item.tag: "x"}), session=session)).session
    assert discard(query.delete(session=session)).session is session
    assert query.session is None


def test_a_restore_does_not_change_the_find_it_was_made_from(database):
    query = SoftItem.find({"rank": 1}, with_deleted=True)
    before = query.get_filter_query()

    restore = discard(query.restore())

    assert query.get_filter_query() == before
    assert restore is not query
    assert restore.update_query == {"$set": {"_deleted_at": None}}


# ---------------------------------------------- the update and delete queries


def test_a_step_of_an_update_gives_a_new_update_and_keeps_the_receiver(
    database, session
):
    update = discard(
        Item.find({"rank": {"$gte": 0}}).update(Set({Item.tag: "x"}))
    )

    more = discard(update.update(Set({Item.rank: 9})))
    with_session = discard(update.set_session(session))
    alias = discard(update.update_many(Set({Item.rank: 5})))

    assert more is not update
    assert with_session is not update
    assert alias is not update
    assert update.update_query == {"$set": {"tag": "x"}}
    assert more.update_query == {"$set": {"tag": "x", "rank": 9}}
    assert alias.update_query == {"$set": {"tag": "x", "rank": 5}}
    assert update.session is None
    assert with_session.session is session


def test_an_upsert_step_gives_a_new_update_and_keeps_the_receiver(database):
    update = discard(Item.find({"rank": 1}).update(Set({Item.tag: "x"})))
    inserted = Item(rank=1)

    result = discard(update.upsert(Set({Item.rank: 2}), on_insert=inserted))

    assert result is not update
    assert update.upsert_insert_doc is None
    assert update.update_query == {"$set": {"tag": "x"}}
    assert result.upsert_insert_doc is inserted


def test_a_step_of_an_update_one_gives_a_new_update_and_keeps_the_receiver(
    database, session
):
    update = discard(one().update(Set({Item.tag: "x"})))

    more = discard(
        update.update(
            Set({Item.rank: 9}), response_type=UpdateResponse.NEW_DOCUMENT
        )
    )

    assert more is not update
    assert update.update_query == {"$set": {"tag": "x"}}
    assert update.response_type != more.response_type
    assert more.update_query == {"$set": {"tag": "x", "rank": 9}}
    assert discard(update.set_session(session)).session is session
    assert update.session is None


def test_set_session_of_a_delete_gives_a_new_delete(database, session):
    for delete in (discard(many().delete()), discard(one().delete())):
        with_session = discard(delete.set_session(session))

        assert with_session is not delete
        assert delete.session is None
        assert with_session.session is session


async def test_an_update_step_alone_does_not_change_what_the_update_writes(
    database,
):
    update = Item.find({"rank": {"$gte": 0}}).update(Set({Item.tag: "x"}))
    discard(update.update(Set({Item.rank: 99})))

    await update

    rows = await Item.find_all().to_list()
    assert sorted(i.rank for i in rows) == list(range(ROWS))
    assert {i.tag for i in rows} == {"x"}


# ----------------------- a run of a cached query does not leave its state


async def test_a_cached_read_leaves_the_find_many_as_it_was(database):
    query = CachedItem.find({"rank": {"$gte": 0}}).sort("rank")
    before = snapshot(query)

    await query.to_list()
    await query.to_list()

    assert snapshot(query) == before


async def test_a_cached_aggregation_leaves_it_as_it_was(database):
    query = CachedItem.find().aggregate([{"$match": {"rank": {"$gte": 0}}}])
    before = snapshot(query)

    assert len(await query.to_list()) == ROWS
    assert len(await query.to_list()) == ROWS

    assert snapshot(query) == before


# --------------------------------------- one query, two tasks and two threads


async def test_one_query_shared_by_two_tasks_gives_independent_results(
    database,
):
    shared = Item.find().sort("rank")

    async def read(n: int) -> list[int]:
        query = shared.limit(n)
        await asyncio.sleep(0)
        return [item.rank for item in await query.to_list()]

    first, second = await asyncio.gather(read(2), read(3))

    assert first == [0, 1]
    assert second == [0, 1, 2]
    assert len(await shared.to_list()) == ROWS


def test_one_query_shared_by_two_threads_gives_independent_chains(database):
    shared = Item.find().sort("rank")
    barrier = threading.Barrier(2)
    made: dict[int, FindMany[Item]] = {}

    def work(n: int) -> None:
        query = shared.limit(n).skip(n)
        barrier.wait()
        made[n] = query

    threads = [threading.Thread(target=work, args=(n,)) for n in (2, 3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    for n in (2, 3):
        stages = made[n].to_pipeline()
        assert {"$skip": n} in stages
        assert {"$limit": n} in stages
    shared_stages = [next(iter(s)) for s in shared.to_pipeline()]
    assert "$skip" not in shared_stages
    assert "$limit" not in shared_stages


def test_a_copy_of_a_query_is_the_query_itself(database):
    query = many()

    assert copy.copy(query) is query
    assert copy.deepcopy(query) is query

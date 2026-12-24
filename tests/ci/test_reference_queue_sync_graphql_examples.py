"""Examples of contracts/reference queue.md, sync.md, graphql.md (#944)."""

import asyncio
from types import SimpleNamespace

import pytest
from bson import ObjectId

from beanie.exceptions import SyncBridgeError
from beanie.fields import BeanieObjectId, PydanticObjectId
from beanie.graphql import OBJECT_ID, by_id_loader
from beanie.queries import SortDirection
from beanie.queue import DependencyType, ScheduledTask, Task
from beanie.sync import run, run_all, stop


def test_the_order_and_the_query_of_a_task():
    assert Task.pop_sort() == [
        ("priority", SortDirection.DESCENDING),
        ("created_at", SortDirection.ASCENDING),
    ]
    assert Task.make_find_query() == {"$and": [{"state": "CREATED"}]}
    assert Task.make_dependency_query("deps", DependencyType.ALL_OF) == {
        "deps": {"$not": {"$elemMatch": {"state": {"$ne": "FINISHED"}}}}
    }
    assert Task.make_dependency_query("dep", DependencyType.DIRECT) == {
        "$or": [{"dep": None}, {"dep.state": {"$eq": "FINISHED"}}]
    }
    assert ScheduledTask.pop_sort() == [
        ("run_at", SortDirection.ASCENDING),
        ("priority", SortDirection.DESCENDING),
        ("created_at", SortDirection.ASCENDING),
    ]


async def _value(value):
    await asyncio.sleep(0)
    return value


async def _slow():
    await asyncio.sleep(5)


async def _boom():
    await asyncio.sleep(0)
    raise ValueError("boom")


def test_the_sync_bridge():
    try:
        assert run(_value(1)) == 1
        assert run_all(_value(1), _value(2)) == [1, 2]
        with pytest.raises(TimeoutError, match=r"longer than 0\.1 seconds"):
            run(_slow(), timeout=0.1)
        with pytest.raises(ValueError, match="boom"):
            run_all(_value(1), _boom())

        async def inside():
            await asyncio.sleep(0)
            call = _value(3)
            try:
                with pytest.raises(SyncBridgeError, match="await"):
                    run(call)
            finally:
                call.close()

        asyncio.run(inside())
    finally:
        stop()


def test_the_graphql_scalar_map():
    assert set(OBJECT_ID) == {PydanticObjectId, BeanieObjectId}


def test_the_graphql_loader():
    first, second = ObjectId(), ObjectId()
    stored = {first: SimpleNamespace(id=first)}

    class Query:
        def __init__(self, ids):
            self.ids = ids

        async def to_list(self):
            return [stored[i] for i in self.ids if i in stored]

    class Model:
        # the model says what its id is (BEANI-2041): an ObjectId
        model_fields = {"id": SimpleNamespace(annotation=PydanticObjectId)}

        @staticmethod
        def find(query):
            return Query(query["_id"]["$in"])

    async def load():
        loader = by_id_loader(Model)
        return await asyncio.gather(
            loader.load(str(second)), loader.load(str(first))
        )

    missing, found = asyncio.run(load())
    assert missing is None
    assert found is stored[first]


def test_a_started_queue_refuses_a_second_start():
    from beanie.exceptions import QueueStartedError

    queue = Task.queue()
    queue.started = True
    with pytest.raises(QueueStartedError, match="already started"):
        asyncio.run(queue.start())


def test_a_cache_with_a_bad_lifetime_is_refused():
    from datetime import timedelta
    from typing import Any, cast

    from beanie.cache._resp import RespCache
    from beanie.exceptions import CacheError

    with pytest.raises(CacheError, match="must be positive"):
        RespCache(cast(Any, object()), expiration_time=timedelta(0))

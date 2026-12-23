"""Concurrent refresh, save, and delete ordering in `QueryStore`: a slow
refresh does not overwrite a query saved while it read or bring back one that
was deleted, callers that find the store stale together make one read, and a
failed read does not block the next refresh."""

import asyncio

import pytest

from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit

ORDERS_QUERY = {"collection": "orders", "pipeline": []}


class SlowBacking:
    """The first `load` takes its snapshot at once and returns it only when
    the gate opens, as a slow database would."""

    def __init__(self, slow_first=True):
        self.items = {}
        self.loads = 0
        self.slow_first = slow_first
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()

    async def load(self):
        self.loads += 1
        snapshot = [
            {"name": name, "ref": f"{owner}:{name}", **item}
            for (owner, name), item in self.items.items()
        ]
        if self.slow_first:
            self.slow_first = False
            self.entered.set()
            await self.gate.wait()
        return snapshot

    async def save(self, name, item):
        self.items[item["owner"], name] = dict(item)
        return f"{item['owner']}:{name}"

    async def delete(self, ref):
        for key in list(self.items):
            if f"{key[0]}:{key[1]}" == ref:
                del self.items[key]


async def test_a_query_saved_during_a_slow_read_is_not_overwritten():
    backing = SlowBacking()
    store = QueryStore(backing=backing)
    reading = asyncio.create_task(store.refresh(max_age=0))
    await backing.entered.wait()
    saving = asyncio.create_task(
        store.asave("mine", ORDERS_QUERY, user="ann", on=ALL_COLLECTIONS)
    )
    await asyncio.sleep(0)
    backing.gate.set()
    await asyncio.gather(reading, saving)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["mine"]
    assert store.get("mine", user="ann", on=ALL_COLLECTIONS) == ORDERS_QUERY
    await store.refresh()
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["mine"]


async def test_a_query_deleted_during_a_slow_read_stays_deleted():
    backing = SlowBacking(slow_first=False)
    store = QueryStore(backing=backing)
    await store.asave(
        "stale_report", ORDERS_QUERY, user="ann", on=ALL_COLLECTIONS
    )
    backing.slow_first = True
    reading = asyncio.create_task(store.refresh(max_age=0))
    await backing.entered.wait()
    deleting = asyncio.create_task(
        store.adelete("stale_report", user="ann", on=ALL_COLLECTIONS)
    )
    await asyncio.sleep(0)
    backing.gate.set()
    await asyncio.gather(reading, deleting)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []
    await store.refresh()
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_callers_that_find_it_stale_together_make_one_read():
    backing = SlowBacking()
    store = QueryStore(backing=backing)
    tasks = [asyncio.create_task(store.refresh()) for _ in range(5)]
    await backing.entered.wait()
    await asyncio.sleep(0)
    backing.gate.set()
    await asyncio.gather(*tasks)
    assert backing.loads == 1


async def test_a_failed_read_does_not_block_the_next_one():
    class FailOnceBacking(SlowBacking):
        async def load(self):
            self.loads += 1
            if self.loads == 1:
                raise TypeError("backing bug")
            return []

    backing = FailOnceBacking(slow_first=False)
    store = QueryStore(backing=backing)
    with pytest.raises(TypeError, match="backing bug"):
        await store.refresh(max_age=0)
    await store.refresh(max_age=0)
    assert backing.loads == 2

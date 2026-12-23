"""Sync and async methods with a backing, plus multi-instance backing sync and
visibility: sync `save` and `delete` refuse when a backing is attached and
point to `asave`/`adelete`, while two store instances sharing a backing pick up
saves and deletes on refresh while preserving per-user visibility."""

import pytest

from beanie.exceptions import MalformedQueryError
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    REFRESH_SECONDS,
    QueryStore,
)

pytestmark = pytest.mark.unit

HIGH_VALUE = {"collection": "orders", "pipeline": [{"$match": {"amount": 1}}]}


class SharedBacking:
    def __init__(self):
        self.items = {}

    async def load(self):
        return [
            {"name": name, "ref": f"{owner}:{name}", **item}
            for (owner, name), item in self.items.items()
        ]

    async def save(self, name, item):
        self.items[item["owner"], name] = dict(item)
        return f"{item['owner']}:{name}"

    async def delete(self, ref):
        for key in list(self.items):
            if f"{key[0]}:{key[1]}" == ref:
                del self.items[key]


def test_the_sync_methods_work_without_a_backing():
    store = QueryStore()
    store.save("high_value", HIGH_VALUE)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["high_value"]
    store.delete("high_value")
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


def test_the_sync_methods_refuse_with_a_backing():
    store = QueryStore(backing=SharedBacking())
    with pytest.raises(MalformedQueryError, match="database") as save_err:
        store.save("high_value", HIGH_VALUE)
    assert "asave" in str(save_err.value.beanie_hint)
    with pytest.raises(MalformedQueryError, match="database") as delete_err:
        store.delete("high_value")
    assert "adelete" in str(delete_err.value.beanie_hint)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_the_async_methods_still_work_with_a_backing():
    store = QueryStore(backing=SharedBacking())
    await store.asave("high_value", HIGH_VALUE, user="ann", on=ALL_COLLECTIONS)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["high_value"]
    await store.adelete("high_value", user="ann", on=ALL_COLLECTIONS)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_two_instances_sharing_a_backing_sync_with_visibility():
    backing = SharedBacking()
    now = [100.0]
    first = QueryStore(backing=backing, clock=lambda: now[0])
    second = QueryStore(backing=backing, clock=lambda: now[0])

    await first.asave("ann_only", HIGH_VALUE, user="ann", on=ALL_COLLECTIONS)
    await first.asave("open_report", HIGH_VALUE, on=ALL_COLLECTIONS)

    await second.refresh()
    assert second.names(user="ann", on=ALL_COLLECTIONS) == [
        "ann_only",
        "open_report",
    ]
    assert second.names(user="bob", on=ALL_COLLECTIONS) == ["open_report"]
    assert second.names(user="boss", admin=True, on=ALL_COLLECTIONS) == [
        "ann_only",
        "open_report",
    ]
    assert second.get("ann_only", user="ann", on=ALL_COLLECTIONS) == HIGH_VALUE

    await first.adelete("ann_only", user="ann", on=ALL_COLLECTIONS)
    # Before REFRESH_SECONDS elapses, cached state is still fresh.
    await second.refresh()
    assert second.names(user="ann", on=ALL_COLLECTIONS) == [
        "ann_only",
        "open_report",
    ]

    now[0] += REFRESH_SECONDS
    await second.refresh()
    assert second.names(user="ann", on=ALL_COLLECTIONS) == ["open_report"]
    assert second.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["open_report"]

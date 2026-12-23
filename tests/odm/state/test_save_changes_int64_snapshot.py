"""`save_changes` and snapshots preserve `bson.Int64` as a 64-bit BSON long.

`bson.Int64` is a subclass of `int` in Python, so a snapshot must distinguish
it from a plain `int`. Rebuilding a map for `$set` (for example after dropping
a sibling key) must keep `Int64` values as `Int64` so MongoDB stores BSON
`long` instead of narrowing them to 32-bit `int`, and switching between plain
`int` and `Int64` of the same numeric value counts as a stored-type change.
"""

from typing import Any

import pytest
from bson import Int64

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class MetricRecord(Document):
    payload: dict[str, Any] = {}
    counter: Any = None

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(MetricRecord, skip_search_indexes=True) as database:
        yield database


async def test_save_changes_preserves_int64_when_sibling_key_dropped(database):
    record = await MetricRecord(
        payload={"count": Int64(5), "temp": 1}
    ).insert()

    collection = MetricRecord.get_pymongo_collection()
    before = await collection.find_one({"_id": record.id})
    assert before is not None
    assert type(before["payload"]["count"]) is Int64

    loaded = await MetricRecord.get(record.id)
    assert loaded is not None
    assert type(loaded.payload["count"]) is Int64

    del loaded.payload["temp"]
    pending = loaded.beanie_state._pending_changes()
    assert pending == {"payload": {"count": 5}}
    assert type(pending["payload"]["count"]) is Int64

    await loaded.save_changes()

    after = await collection.find_one({"_id": record.id})
    assert after is not None
    assert after["payload"] == {"count": 5}
    assert type(after["payload"]["count"]) is Int64

    typed_match = await collection.find_one(
        {"_id": record.id, "payload.count": {"$type": "long"}}
    )
    assert typed_match is not None


async def test_saved_state_preserves_int64_type(database):
    record = await MetricRecord(
        payload={"count": Int64(5)}, counter=Int64(7)
    ).insert()

    saved = record.beanie_state.saved_state
    assert saved is not None
    assert saved["counter"] == 7
    assert type(saved["counter"]) is Int64
    assert saved["payload"]["count"] == 5
    assert type(saved["payload"]["count"]) is Int64


async def test_save_changes_detects_plain_int_to_int64_type_change(database):
    record = await MetricRecord(counter=5).insert()
    collection = MetricRecord.get_pymongo_collection()
    assert (
        await collection.find_one(
            {"_id": record.id, "counter": {"$type": "int"}}
        )
        is not None
    )

    record.counter = Int64(5)
    assert record.beanie_state.is_changed is True
    changes = record.beanie_state.changes()
    assert changes == {"counter": 5}
    assert type(changes["counter"]) is Int64

    await record.save_changes()

    after = await collection.find_one({"_id": record.id})
    assert after is not None
    assert after["counter"] == 5
    assert type(after["counter"]) is Int64
    assert (
        await collection.find_one(
            {"_id": record.id, "counter": {"$type": "long"}}
        )
        is not None
    )


async def test_save_changes_detects_int64_to_plain_int_type_change(database):
    record = await MetricRecord(counter=Int64(5)).insert()
    collection = MetricRecord.get_pymongo_collection()

    record.counter = 5
    assert record.beanie_state.is_changed is True
    changes = record.beanie_state.changes()
    assert changes == {"counter": 5}
    assert type(changes["counter"]) is int

    await record.save_changes()

    after = await collection.find_one({"_id": record.id})
    assert after is not None
    assert after["counter"] == 5
    assert type(after["counter"]) is int
    assert (
        await collection.find_one(
            {"_id": record.id, "counter": {"$type": "int"}}
        )
        is not None
    )


async def test_unchanged_int64_is_not_reported_as_changed(database):
    record = await MetricRecord(counter=Int64(5)).insert()
    record.counter = Int64(5)
    assert record.beanie_state.is_changed is False
    assert record.beanie_state.changes() == {}

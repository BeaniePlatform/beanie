"""Single rule for in-memory document values after writes (decision 1084 C):
writes that reload from MongoDB (`save_changes()`, `update()`, `set()`)
reflect what MongoDB returned; writes that do not reload (`insert()`,
`save()`, `replace()`, or any write queued on a `BulkWriter`) leave the
in-memory field values unchanged."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.operators import Set
from tests.support.database import DSN_VARIABLE, init, server_dsn

pytestmark = pytest.mark.contract

PLUS_TWO = timezone(timedelta(hours=2))


class EventStamp(Document):
    label: str = "created"
    happened_at: datetime


class TrackedEventStamp(Document):
    label: str = "created"
    happened_at: datetime

    class Settings:
        use_state_management = True


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    async with init(EventStamp, TrackedEventStamp) as database:
        yield database


async def _raw_when(model: type[Document], document_id: Any) -> datetime:
    row = await model.beanie_model.pymongo_collection().find_one(
        {"_id": document_id}
    )
    assert row is not None
    return row["happened_at"]


async def test_non_reloading_writes_keep_in_memory_timezone_while_storing_utc(
    database,
):
    first = datetime(2026, 1, 2, 12, 0, tzinfo=PLUS_TWO)
    doc = await EventStamp(happened_at=first).insert()
    assert doc.happened_at == first
    assert doc.happened_at.utcoffset() == timedelta(hours=2)
    assert await _raw_when(EventStamp, doc.id) == datetime(2026, 1, 2, 10, 0)

    second = datetime(2026, 1, 3, 12, 0, tzinfo=PLUS_TWO)
    doc.happened_at = second
    await doc.save()
    assert doc.happened_at == second
    assert doc.happened_at.utcoffset() == timedelta(hours=2)
    assert await _raw_when(EventStamp, doc.id) == datetime(2026, 1, 3, 10, 0)

    third = datetime(2026, 1, 4, 12, 0, tzinfo=PLUS_TWO)
    doc.happened_at = third
    await doc.replace()
    assert doc.happened_at == third
    assert doc.happened_at.utcoffset() == timedelta(hours=2)
    assert await _raw_when(EventStamp, doc.id) == datetime(2026, 1, 4, 10, 0)

    fresh = EventStamp(happened_at=first)
    await fresh.save()
    assert fresh.happened_at == first
    assert fresh.happened_at.utcoffset() == timedelta(hours=2)
    assert await _raw_when(EventStamp, fresh.id) == datetime(2026, 1, 2, 10, 0)

    tracked = await TrackedEventStamp(happened_at=first).insert()
    tracked.happened_at = second
    await tracked.save()
    assert tracked.happened_at == second
    assert tracked.happened_at.utcoffset() == timedelta(hours=2)
    assert await _raw_when(TrackedEventStamp, tracked.id) == datetime(
        2026, 1, 3, 10, 0
    )


async def test_reloading_writes_reflect_what_mongodb_returned_on_default_client(
    database,
):
    initial = datetime(2026, 1, 2, 12, 0, tzinfo=PLUS_TWO)
    tracked = await TrackedEventStamp(happened_at=initial).insert()
    assert tracked.happened_at.utcoffset() == timedelta(hours=2)

    updated = datetime(2026, 1, 3, 12, 0, tzinfo=PLUS_TWO)
    tracked.happened_at = updated
    await tracked.save_changes()
    assert tracked.happened_at == datetime(2026, 1, 3, 10, 0)
    assert tracked.happened_at.tzinfo is None

    plain = await EventStamp(happened_at=initial).insert()
    via_update = datetime(2026, 1, 4, 12, 0, tzinfo=PLUS_TWO)
    await plain.update(Set({EventStamp.happened_at: via_update}))
    assert plain.happened_at == datetime(2026, 1, 4, 10, 0)
    assert plain.happened_at.tzinfo is None

    via_set = datetime(2026, 1, 5, 12, 0, tzinfo=PLUS_TWO)
    await plain.set({EventStamp.happened_at: via_set})
    assert plain.happened_at == datetime(2026, 1, 5, 10, 0)
    assert plain.happened_at.tzinfo is None


async def test_reloading_writes_reflect_utc_on_tz_aware_client(monkeypatch):
    dsn = server_dsn()
    joiner = "&" if "?" in dsn else ("?" if dsn.endswith("/") else "/?")
    monkeypatch.setenv(
        DSN_VARIABLE,
        dsn + joiner + "tz_aware=true&uuidRepresentation=standard",
    )
    async with init(EventStamp, TrackedEventStamp):
        initial = datetime(2026, 1, 2, 12, 0, tzinfo=PLUS_TWO)
        tracked = await TrackedEventStamp(happened_at=initial).insert()
        assert tracked.happened_at.utcoffset() == timedelta(hours=2)

        saved_val = datetime(2026, 1, 3, 12, 0, tzinfo=PLUS_TWO)
        tracked.happened_at = saved_val
        await tracked.save()
        assert tracked.happened_at.utcoffset() == timedelta(hours=2)

        replaced_val = datetime(2026, 1, 4, 12, 0, tzinfo=PLUS_TWO)
        tracked.happened_at = replaced_val
        await tracked.replace()
        assert tracked.happened_at.utcoffset() == timedelta(hours=2)

        changed_val = datetime(2026, 1, 5, 12, 0, tzinfo=PLUS_TWO)
        tracked.happened_at = changed_val
        await tracked.save_changes()
        assert tracked.happened_at == datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        assert tracked.happened_at.utcoffset() == timedelta(0)

        set_val = datetime(2026, 1, 6, 12, 0, tzinfo=PLUS_TWO)
        await tracked.set({TrackedEventStamp.happened_at: set_val})
        assert tracked.happened_at == datetime(2026, 1, 6, 10, 0, tzinfo=UTC)
        assert tracked.happened_at.utcoffset() == timedelta(0)


async def test_bulk_writer_queued_writes_do_not_reload_in_memory_value(
    database,
):
    initial = datetime(2026, 1, 2, 12, 0, tzinfo=PLUS_TWO)
    tracked = await TrackedEventStamp(happened_at=initial).insert()
    queued_val = datetime(2026, 1, 3, 12, 0, tzinfo=PLUS_TWO)
    tracked.happened_at = queued_val

    async with BulkWriter() as writer:
        await tracked.save_changes(bulk_writer=writer)

    assert tracked.happened_at == queued_val
    assert tracked.happened_at.utcoffset() == timedelta(hours=2)
    assert await _raw_when(TrackedEventStamp, tracked.id) == datetime(
        2026, 1, 3, 10, 0
    )

    plain = await EventStamp(happened_at=initial).insert()
    set_val = datetime(2026, 1, 4, 12, 0, tzinfo=PLUS_TWO)
    async with BulkWriter() as writer:
        await plain.set({EventStamp.happened_at: set_val}, bulk_writer=writer)

    assert plain.happened_at == initial
    assert plain.happened_at.utcoffset() == timedelta(hours=2)
    assert await _raw_when(EventStamp, plain.id) == datetime(2026, 1, 4, 10, 0)

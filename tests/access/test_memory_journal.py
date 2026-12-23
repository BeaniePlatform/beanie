"""The journal of the local run lives in memory: the same entries as the one
in the database, read the same way, never written anywhere and bounded."""

from __future__ import annotations

import datetime as dt

import pytest

from beanie._modes import Keep
from beanie.platform.access._journal import MemoryJournal

pytestmark = pytest.mark.feature

CAPACITY = 100
START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> dt.datetime:
        return self.now

    def pass_days(self, days: int) -> None:
        self.now += dt.timedelta(days=days)


async def _change(
    journal: MemoryJournal,
    collection: str = "orders",
    doc_id: int = 1,
) -> object:
    entry = await journal.begin(
        action="update",
        collection=collection,
        doc_ids=[doc_id],
        detail={"changes": ["state"]},
    )
    await journal.finish(entry, ok=True, affected=1)
    return entry


async def test_an_entry_is_pending_until_it_is_closed() -> None:
    journal = MemoryJournal(ttl=dt.timedelta(days=1), capacity=CAPACITY)
    entry = await journal.begin(
        action="update", collection="orders", doc_ids=[1], detail={}
    )
    [open_] = await journal.entries("orders", 1)
    assert open_.status == "pending"
    await journal.finish(entry, ok=True, affected=1)
    [closed] = await journal.entries("orders", 1)
    assert closed.status == "done"
    assert closed.affected == 1


async def test_a_failed_entry_keeps_its_error() -> None:
    journal = MemoryJournal(ttl=dt.timedelta(days=1), capacity=CAPACITY)
    entry = await journal.begin(
        action="delete", collection="orders", doc_ids=[1], detail={}
    )
    await journal.finish(entry, ok=False, affected=0, error="refused")
    [found] = await journal.entries("orders", 1)
    assert (found.status, found.error) == ("failed", "refused")


async def test_the_ids_known_after_the_change_and_a_note_are_written() -> None:
    journal = MemoryJournal(ttl=dt.timedelta(days=1), capacity=CAPACITY)
    entry = await journal.begin(
        action="insert", collection="orders", doc_ids=[], detail={}
    )
    await journal.finish(
        entry, ok=True, affected=1, doc_ids=[7], note="made", status="done"
    )
    [found] = await journal.entries("orders", 7)
    assert found.doc_total == 1
    assert found.detail["note"] == "made"


async def test_the_entries_of_one_document_come_newest_first() -> None:
    clock = Clock()
    journal = MemoryJournal(
        ttl=dt.timedelta(days=30), clock=clock, capacity=CAPACITY
    )
    await _change(journal, doc_id=1)
    clock.pass_days(1)
    await _change(journal, doc_id=2)
    clock.pass_days(1)
    await _change(journal, doc_id=1)
    found = await journal.entries("orders", 1)
    assert [e.at for e in found] == [
        START + dt.timedelta(days=2),
        START,
    ]
    assert await journal.entries("items", 1) == []


async def test_the_limit_of_a_read_is_kept() -> None:
    journal = MemoryJournal(ttl=dt.timedelta(days=30), capacity=CAPACITY)
    for _ in range(5):
        await _change(journal)
    assert len(await journal.entries("orders", 1, limit=3)) == 3


async def test_a_security_entry_is_apart_from_the_data_entries() -> None:
    journal = MemoryJournal(ttl=dt.timedelta(days=1), capacity=CAPACITY)
    await _change(journal)
    await journal.begin(
        action="grant",
        collection="(rights)",
        doc_ids=[],
        detail={},
        security=True,
    )
    [only] = await journal.security_entries()
    assert only.security is True
    assert only.expires_at is None
    assert len(await journal.entries("orders", 1)) == 1


async def test_an_entry_that_ran_out_is_gone() -> None:
    clock = Clock()
    journal = MemoryJournal(
        ttl=dt.timedelta(days=2), clock=clock, capacity=CAPACITY
    )
    await _change(journal)
    clock.pass_days(1)
    assert len(await journal.entries("orders", 1)) == 1
    clock.pass_days(1)
    assert await journal.entries("orders", 1) == []


async def test_a_collection_with_a_span_of_its_own_and_one_kept_for_good() -> (
    None
):
    clock = Clock()
    spans: dict[str, dt.timedelta | Keep] = {
        "orders": dt.timedelta(days=1),
        "audit": Keep.FOREVER,
    }
    journal = MemoryJournal(
        ttl=dt.timedelta(days=10),
        ttl_of=lambda name: spans.get(name),
        clock=clock,
        capacity=CAPACITY,
    )
    await _change(journal, "orders")
    await _change(journal, "audit")
    await _change(journal, "items")
    clock.pass_days(5)
    assert await journal.entries("orders", 1) == []
    assert len(await journal.entries("audit", 1)) == 1
    assert len(await journal.entries("items", 1)) == 1
    clock.pass_days(10)
    assert len(await journal.entries("audit", 1)) == 1
    assert await journal.entries("items", 1) == []


async def test_a_journal_without_a_span_keeps_its_entries() -> None:
    clock = Clock()
    journal = MemoryJournal(ttl=Keep.FOREVER, clock=clock, capacity=CAPACITY)
    await _change(journal)
    clock.pass_days(36000)
    assert len(await journal.entries("orders", 1)) == 1


async def test_the_oldest_entries_go_when_the_journal_is_full() -> None:
    clock = Clock()
    journal = MemoryJournal(ttl=Keep.FOREVER, clock=clock, capacity=3)
    for number in range(5):
        await _change(journal, doc_id=number)
        clock.pass_days(1)
    assert await journal.entries("orders", 0) == []
    assert await journal.entries("orders", 1) == []
    assert [i for i in range(5) if await journal.entries("orders", i)] == [
        2,
        3,
        4,
    ]


async def test_a_close_of_an_entry_that_is_gone_is_not_an_error() -> None:
    journal = MemoryJournal(ttl=dt.timedelta(days=1), capacity=1)
    first = await journal.begin(
        action="update", collection="orders", doc_ids=[1], detail={}
    )
    await journal.begin(
        action="update", collection="orders", doc_ids=[2], detail={}
    )
    await journal.finish(first, ok=True, affected=1)
    assert await journal.entries("orders", 1) == []


async def test_a_returned_entry_is_a_copy_the_journal_does_not_share() -> None:
    journal = MemoryJournal(ttl=dt.timedelta(days=1), capacity=CAPACITY)
    entry = await journal.begin(
        action="update",
        collection="orders",
        doc_ids=[1],
        detail={"changes": {"state": {"changed": True}}},
    )
    await journal.finish(entry, ok=True, affected=1)
    [seen] = await journal.entries("orders", 1)
    seen.detail["changes"]["state"]["changed"] = False
    seen.doc_ids.append(99)
    [again] = await journal.entries("orders", 1)
    assert again.detail["changes"]["state"] == {"changed": True}
    assert again.doc_ids == [1]
    assert again.status == "done"

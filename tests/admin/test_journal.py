"""Feature tests for the admin edit journal: pending/done/failed lifecycle, ordering, capping, and failure handling."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import JournalError
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import Journal, journal_collection
from tests.support.admin import failpoint_database
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature


@pytest.fixture
def journal(scratch_db: AsyncDatabase[Any]) -> Journal:
    return Journal(scratch_db)


async def test_reading_the_journal_creates_nothing(
    journal: Journal, scratch_db: AsyncDatabase[Any]
) -> None:
    assert await journal.entries("orders", 1) == []
    assert (
        journal_collection(SERVICE_COLLECTION)
        not in await scratch_db.list_collection_names()
    )


async def test_the_first_entry_makes_the_collection_and_its_index(
    journal: Journal, scratch_db: AsyncDatabase[Any]
) -> None:
    await journal.begin(
        action="update", collection="orders", doc_ids=[1], detail={"a": 1}
    )
    assert (
        journal_collection(SERVICE_COLLECTION)
        in await scratch_db.list_collection_names()
    )
    indexes = await scratch_db[
        journal_collection(SERVICE_COLLECTION)
    ].index_information()
    assert "journal_by_document" in indexes


async def test_an_entry_starts_pending_and_is_closed_when_done(
    journal: Journal,
) -> None:
    entry = await journal.begin(
        action="update",
        collection="orders",
        doc_ids=[7],
        detail={"changes": {"n": {"old": 1, "new": 2}}},
        user="ann",
    )
    [pending] = await journal.entries("orders", 7)
    assert pending.status == "pending"
    assert pending.user == "ann"
    assert pending.action == "update"
    assert pending.detail["changes"]["n"] == {"old": 1, "new": 2}
    await journal.finish(entry, ok=True, affected=1)
    [done] = await journal.entries("orders", 7)
    assert done.status == "done"
    assert done.affected == 1
    assert done.closed is not None


async def test_a_failed_change_is_recorded_as_failed(journal: Journal) -> None:
    entry = await journal.begin(
        action="delete", collection="orders", doc_ids=[1], detail={}
    )
    await journal.finish(entry, ok=False, affected=0, error="refused")
    [failed] = await journal.entries("orders", 1)
    assert failed.status == "failed"
    assert failed.error == "refused"


async def test_entries_are_found_by_document_newest_first(
    journal: Journal,
) -> None:
    for number in (1, 2, 3):
        await journal.begin(
            action="update",
            collection="orders",
            doc_ids=[5],
            detail={"n": number},
        )
    await journal.begin(
        action="update", collection="orders", doc_ids=[6], detail={}
    )
    await journal.begin(
        action="update", collection="other", doc_ids=[5], detail={}
    )
    found = await journal.entries("orders", 5)
    assert [e.detail["n"] for e in found] == [3, 2, 1]


async def test_many_documents_are_capped_but_counted(journal: Journal) -> None:
    ids = list(range(1500))
    await journal.begin(
        action="delete", collection="orders", doc_ids=ids, detail={}
    )
    [entry] = await journal.entries("orders", 3)
    assert len(entry.doc_ids) == 1000
    assert entry.doc_total == 1500


async def test_without_the_right_to_write_nothing_may_be_changed() -> None:
    async with failpoint_database("journal_refuse") as db:
        journal = Journal(db)
        async with failpoint(
            db.client,
            data={
                "failCommands": ["createIndexes", "insert"],
                "errorCode": 13,
            },
        ):
            with pytest.raises(JournalError) as caught:
                await journal.begin(
                    action="update",
                    collection="orders",
                    doc_ids=[1],
                    detail={},
                )
        assert "nothing was changed" in caught.value.message
        assert SERVICE_COLLECTION in caught.value.beanie_hint


async def test_closing_an_entry_never_raises() -> None:
    async with failpoint_database("journal_finish") as db:
        journal = Journal(db)
        entry = await journal.begin(
            action="update", collection="orders", doc_ids=[1], detail={}
        )
        async with failpoint(
            db.client,
            data={"failCommands": ["update"], "errorCode": 13},
        ):
            await journal.finish(entry, ok=True, affected=1)
        [still_pending] = await journal.entries("orders", 1)
        assert still_pending.status == "pending"

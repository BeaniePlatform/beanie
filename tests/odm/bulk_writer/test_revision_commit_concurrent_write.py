"""`BulkWriter.commit()` decides revision-conflict outcomes from the write
response instead of re-reading the collection after the write, so a concurrent
update or delete that lands after our bulk write succeeded does not cause a
false `RevisionConflictError` across `replace`, `save` (including upserts), and
`update`."""

from collections.abc import Callable, Iterator
from typing import Any
from uuid import uuid4

import pytest
from bson.binary import Binary
from pymongo import MongoClient, monitoring

from beanie import Document
from beanie.actions import Replace, Save, Update, after_event
from beanie.bulk import BulkWriter
from beanie.exceptions import RevisionConflictError
from beanie.fields import PydanticObjectId
from tests.support.bulk_writer import configure_send_way
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.feature

AFTER_EVENTS_LOG: list[tuple[str, str]] = []


class LedgerEntry(Document):
    note: str = ""

    class Settings:
        use_revision = True

    @after_event(Replace)
    def record_after_replace(self) -> None:
        AFTER_EVENTS_LOG.append(("replace", self.note))

    @after_event(Save)
    def record_after_save(self) -> None:
        AFTER_EVENTS_LOG.append(("save", self.note))

    @after_event(Update)
    def record_after_update(self) -> None:
        AFTER_EVENTS_LOG.append(("update", self.note))


@pytest.fixture(autouse=True)
def clear_after_events_log() -> Iterator[None]:
    AFTER_EVENTS_LOG.clear()
    yield
    AFTER_EVENTS_LOG.clear()


class _PostBulkWriteHook(monitoring.CommandListener):
    """Runs a real concurrent database action immediately after the bulk write
    command succeeds, and records any `find` commands sent during `commit()`."""

    def __init__(self) -> None:
        self.action: Callable[[], None] | None = None
        self.tracking_finds = False
        self.find_commands: list[dict[str, Any]] = []
        self.error: BaseException | None = None

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if self.tracking_finds and event.command_name == "find":
            self.find_commands.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        if self.action is not None and event.command_name in {
            "bulkWrite",
            "update",
        }:
            callback = self.action
            self.action = None
            try:
                callback()
            except BaseException as exc:
                self.error = exc

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


def _make_concurrent_update(
    db_name: str,
    collection_name: str,
    doc_id: Any,
    note: str = "concurrent",
) -> Callable[[], None]:
    def _run() -> None:
        sync_client: MongoClient[Any] = MongoClient(server_dsn())
        try:
            sync_client[db_name][collection_name].update_one(
                {"_id": doc_id},
                {
                    "$set": {
                        "note": note,
                        "_revision_id": Binary.from_uuid(uuid4()),
                    }
                },
            )
        finally:
            sync_client.close()

    return _run


def _assert_revision_conflict(
    error: RevisionConflictError,
    entry: LedgerEntry,
) -> None:
    message = str(error)
    assert "revision" in message
    assert "LedgerEntry" in message
    assert str(entry.id) in message
    assert "ignore_revision=True" in error.beanie_hint


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_concurrent_update_after_bulk_replace_does_not_raise_revision_conflict(
    way: str,
) -> None:
    listener = _PostBulkWriteHook()
    async with scratch_database(
        "bulk_rev_race", listeners=[listener]
    ) as database:
        await init_on(database, LedgerEntry)
        await configure_send_way(database.client, way, LedgerEntry)

        entry = await LedgerEntry(note="initial").insert()
        initial_revision = entry.beanie_revision_id
        collection_name = str(LedgerEntry.beanie_model.collection_name)

        entry.note = "mine"
        writer = BulkWriter()
        await entry.replace(bulk_writer=writer)

        listener.action = _make_concurrent_update(
            database.name, collection_name, entry.id
        )
        listener.tracking_finds = True
        try:
            await writer.commit()
        finally:
            listener.tracking_finds = False

        assert listener.error is None
        assert AFTER_EVENTS_LOG == [("replace", "mine")]
        assert entry.beanie_revision_id != initial_revision
        assert listener.find_commands == []
        stored = await LedgerEntry.get(entry.id)
        assert stored is not None
        assert stored.note == "concurrent"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_concurrent_delete_after_bulk_replace_does_not_raise_revision_conflict(
    way: str,
) -> None:
    listener = _PostBulkWriteHook()
    async with scratch_database(
        "bulk_rev_del", listeners=[listener]
    ) as database:
        await init_on(database, LedgerEntry)
        await configure_send_way(database.client, way, LedgerEntry)

        entry = await LedgerEntry(note="initial").insert()
        initial_revision = entry.beanie_revision_id
        collection_name = str(LedgerEntry.beanie_model.collection_name)

        def concurrent_delete() -> None:
            sync_client: MongoClient[Any] = MongoClient(server_dsn())
            try:
                sync_client[database.name][collection_name].delete_one(
                    {"_id": entry.id}
                )
            finally:
                sync_client.close()

        entry.note = "mine"
        writer = BulkWriter()
        await entry.replace(bulk_writer=writer)

        listener.action = concurrent_delete
        listener.tracking_finds = True
        try:
            await writer.commit()
        finally:
            listener.tracking_finds = False

        assert listener.error is None
        assert AFTER_EVENTS_LOG == [("replace", "mine")]
        assert entry.beanie_revision_id != initial_revision
        assert listener.find_commands == []
        assert await LedgerEntry.get(entry.id) is None


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_concurrent_update_after_bulk_save_upsert_does_not_raise_revision_conflict(
    way: str,
) -> None:
    listener = _PostBulkWriteHook()
    async with scratch_database(
        "bulk_rev_save", listeners=[listener]
    ) as database:
        await init_on(database, LedgerEntry)
        await configure_send_way(database.client, way, LedgerEntry)

        entry = LedgerEntry(id=PydanticObjectId(), note="upserted")
        collection_name = str(LedgerEntry.beanie_model.collection_name)

        writer = BulkWriter()
        await entry.save(bulk_writer=writer)

        listener.action = _make_concurrent_update(
            database.name, collection_name, entry.id
        )
        listener.tracking_finds = True
        try:
            await writer.commit()
        finally:
            listener.tracking_finds = False

        assert listener.error is None
        assert AFTER_EVENTS_LOG == [("save", "upserted")]
        assert entry.beanie_revision_id is not None
        assert listener.find_commands == []
        stored = await LedgerEntry.get(entry.id)
        assert stored is not None
        assert stored.note == "concurrent"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_concurrent_update_after_bulk_update_does_not_raise_revision_conflict(
    way: str,
) -> None:
    listener = _PostBulkWriteHook()
    async with scratch_database(
        "bulk_rev_upd", listeners=[listener]
    ) as database:
        await init_on(database, LedgerEntry)
        await configure_send_way(database.client, way, LedgerEntry)

        entry = await LedgerEntry(note="initial").insert()
        initial_revision = entry.beanie_revision_id
        collection_name = str(LedgerEntry.beanie_model.collection_name)

        writer = BulkWriter()
        await entry.update({"$set": {"note": "mine"}}, bulk_writer=writer)

        listener.action = _make_concurrent_update(
            database.name, collection_name, entry.id
        )
        listener.tracking_finds = True
        try:
            await writer.commit()
        finally:
            listener.tracking_finds = False

        assert listener.error is None
        assert AFTER_EVENTS_LOG == [("update", "initial")]
        assert entry.beanie_revision_id != initial_revision
        assert listener.find_commands == []
        stored = await LedgerEntry.get(entry.id)
        assert stored is not None
        assert stored.note == "concurrent"


async def test_client_bulk_write_conflict_uses_verbose_results_without_find_read() -> (
    None
):
    listener = _PostBulkWriteHook()
    async with scratch_database(
        "bulk_rev_verbose", listeners=[listener]
    ) as database:
        await init_on(database, LedgerEntry)
        await configure_send_way(
            database.client, "client_bulk_write", LedgerEntry
        )

        stale = await LedgerEntry(note="initial").insert()
        fresh = await LedgerEntry(note="initial").insert()

        other = await LedgerEntry.get(stale.id)
        assert other is not None
        other.note = "other"
        await other.save()

        collection_name = str(LedgerEntry.beanie_model.collection_name)

        stale.note = "mine-stale"
        fresh.note = "mine-fresh"
        writer = BulkWriter()
        await stale.replace(bulk_writer=writer)
        await fresh.replace(bulk_writer=writer)

        AFTER_EVENTS_LOG.clear()
        listener.action = _make_concurrent_update(
            database.name, collection_name, fresh.id, note="concurrent-fresh"
        )
        listener.tracking_finds = True
        try:
            with pytest.raises(RevisionConflictError) as caught:
                await writer.commit()
        finally:
            listener.tracking_finds = False

        assert listener.error is None
        _assert_revision_conflict(caught.value, stale)
        assert str(fresh.id) not in str(caught.value)
        assert AFTER_EVENTS_LOG == [("replace", "mine-fresh")]
        assert listener.find_commands == []


async def test_queues_single_stale_write_detects_conflict_without_find_read() -> (
    None
):
    listener = _PostBulkWriteHook()
    async with scratch_database(
        "bulk_rev_single_q", listeners=[listener]
    ) as database:
        await init_on(database, LedgerEntry)
        await configure_send_way(database.client, "queues", LedgerEntry)

        stale = await LedgerEntry(note="initial").insert()
        other = await LedgerEntry.get(stale.id)
        assert other is not None
        other.note = "other"
        await other.save()

        stale.note = "mine-stale"
        writer = BulkWriter()
        await stale.replace(bulk_writer=writer)

        AFTER_EVENTS_LOG.clear()
        listener.tracking_finds = True
        try:
            with pytest.raises(RevisionConflictError) as caught:
                await writer.commit()
        finally:
            listener.tracking_finds = False

        _assert_revision_conflict(caught.value, stale)
        assert AFTER_EVENTS_LOG == []
        assert listener.find_commands == []


class HookFailureEntry(Document):
    note: str = ""

    class Settings:
        use_revision = True

    @after_event(Replace)
    def fail_on_boom(self) -> None:
        if self.note == "boom":
            raise RuntimeError("hook boom")


async def test_queues_batch_with_update_many_falls_back_cleanly_when_no_conflict() -> (
    None
):
    listener = _PostBulkWriteHook()
    async with scratch_database(
        "bulk_rev_umany", listeners=[listener]
    ) as database:
        await init_on(database, LedgerEntry)
        await configure_send_way(database.client, "queues", LedgerEntry)

        entry = await LedgerEntry(note="initial").insert()
        sibling = await LedgerEntry(note="batch-target").insert()
        initial_revision = entry.beanie_revision_id

        entry.note = "mine"
        writer = BulkWriter()
        await entry.replace(bulk_writer=writer)
        await LedgerEntry.find(LedgerEntry.note == "batch-target").update(
            {"$set": {"note": "batch-updated"}},
            bulk_writer=writer,
        )

        listener.tracking_finds = True
        try:
            await writer.commit()
        finally:
            listener.tracking_finds = False

        assert AFTER_EVENTS_LOG == [("replace", "mine")]
        assert entry.beanie_revision_id != initial_revision
        assert len(listener.find_commands) == 1
        stored_entry = await LedgerEntry.get(entry.id)
        stored_sibling = await LedgerEntry.get(sibling.id)
        assert stored_entry is not None
        assert stored_entry.note == "mine"
        assert stored_sibling is not None
        assert stored_sibling.note == "batch-updated"


async def test_after_hook_error_attaches_revision_conflict_as_note() -> None:
    async with scratch_database("bulk_rev_note") as database:
        await init_on(database, HookFailureEntry)
        await configure_send_way(
            database.client, "client_bulk_write", HookFailureEntry
        )

        stale = await HookFailureEntry(note="initial").insert()
        fresh = await HookFailureEntry(note="initial").insert()

        other = await HookFailureEntry.get(stale.id)
        assert other is not None
        other.note = "other"
        await other.save()

        stale.note = "mine-stale"
        fresh.note = "boom"
        writer = BulkWriter()
        await stale.replace(bulk_writer=writer)
        await fresh.replace(bulk_writer=writer)

        with pytest.raises(RuntimeError, match="hook boom") as caught:
            await writer.commit()

        notes = getattr(caught.value, "__notes__", [])
        assert any(
            "revision" in note and str(stale.id) in note for note in notes
        )

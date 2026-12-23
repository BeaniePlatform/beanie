"""Revision conflict detection on `BulkWriter` commits: stale `replace` / `save`
on ordered and unordered writers, non-conflicting sibling writes, revision
state updates, `ignore_revision=True`, replace-then-delete, deleted-elsewhere
rows, linked cascade conflicts, and transaction rollback."""

from collections.abc import Iterator

import pytest

from beanie import Document
from beanie.actions import Replace, after_event
from beanie.bulk import BulkWriter
from beanie.exceptions import RevisionConflictError
from beanie.fields import Link, WriteRules
from tests.support.bulk_writer import configure_send_way
from tests.support.database import init, require_replica_set

pytestmark = pytest.mark.feature

AFTER_REPLACE_SEEN: list[str] = []


class VersionedComponent(Document):
    note: str = ""

    class Settings:
        use_revision = True

    @after_event(Replace)
    def record_after_replace(self) -> None:
        AFTER_REPLACE_SEEN.append(self.note)


class Assembly(Document):
    label: str = ""
    component: Link[VersionedComponent] | None = None


@pytest.fixture(autouse=True)
def clear_after_replace_log() -> Iterator[None]:
    AFTER_REPLACE_SEEN.clear()
    yield
    AFTER_REPLACE_SEEN.clear()


async def _move_concurrently(component: VersionedComponent) -> None:
    other = await VersionedComponent.get(component.id)
    assert other is not None
    other.note = "other"
    await other.save()


def _assert_revision_conflict(
    error: RevisionConflictError, component: VersionedComponent
) -> None:
    message = str(error)
    assert "revision" in message
    assert "VersionedComponent" in message
    assert str(component.id) in message
    assert "ignore_revision=True" in error.beanie_hint


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
@pytest.mark.parametrize("ordered", [True, False])
async def test_a_stale_replace_raises_with_an_ordered_or_unordered_writer(
    way: str, ordered: bool
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        await _move_concurrently(component)
        component.note = "mine"
        writer = BulkWriter(ordered=ordered)
        await component.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, component)
        stored = await VersionedComponent.get(component.id)
        assert stored is not None
        assert stored.note == "other"
        assert AFTER_REPLACE_SEEN == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_other_operations_of_the_queue_are_applied(way: str) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        stale = await VersionedComponent(note="initial").insert()
        fresh = await VersionedComponent(note="initial").insert()
        await _move_concurrently(stale)
        stale.note = "mine-stale"
        fresh.note = "mine-fresh"
        writer = BulkWriter()
        await stale.replace(bulk_writer=writer)
        await fresh.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, stale)
        stored_stale = await VersionedComponent.get(stale.id)
        stored_fresh = await VersionedComponent.get(fresh.id)
        assert stored_stale is not None
        assert stored_fresh is not None
        assert stored_stale.note == "other"
        assert stored_fresh.note == "mine-fresh"
        assert AFTER_REPLACE_SEEN == ["mine-fresh"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_stale_save_with_a_writer_raises_too(way: str) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        await _move_concurrently(component)
        component.note = "mine"
        writer = BulkWriter()
        await component.save(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, component)
        stored = await VersionedComponent.get(component.id)
        assert stored is not None
        assert stored.note == "other"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_current_replace_still_commits(way: str) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        component.note = "mine"
        writer = BulkWriter()
        await component.replace(bulk_writer=writer)
        await writer.commit()
        stored = await VersionedComponent.get(component.id)
        assert stored is not None
        assert stored.note == "mine"
        assert AFTER_REPLACE_SEEN == ["mine"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_the_failed_write_keeps_its_revision_and_the_others_get_theirs(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        stale = await VersionedComponent(note="initial").insert()
        fresh = await VersionedComponent(note="initial").insert()
        await _move_concurrently(stale)
        stale.note, fresh.note = "mine", "mine"
        old_stale_revision = stale.beanie_state.revision_id
        old_fresh_revision = fresh.beanie_state.revision_id
        writer = BulkWriter()
        await stale.replace(bulk_writer=writer)
        await fresh.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, stale)
        assert stale.beanie_state.revision_id == old_stale_revision
        assert fresh.beanie_state.revision_id != old_fresh_revision


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_ignore_revision_writes_over_the_other_change(way: str) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        await _move_concurrently(component)
        component.note = "mine"
        writer = BulkWriter()
        await component.replace(bulk_writer=writer, ignore_revision=True)
        await writer.commit()
        stored = await VersionedComponent.get(component.id)
        assert stored is not None
        assert stored.note == "mine"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_replace_and_a_delete_of_one_row_do_not_raise(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        component.note = "mine"
        writer = BulkWriter()
        await component.replace(bulk_writer=writer)
        await component.delete(bulk_writer=writer)
        await writer.commit()
        assert await VersionedComponent.get(component.id) is None


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_writes_of_one_row_are_not_flagged_as_lost(way: str) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        component.note = "first"
        writer = BulkWriter()
        await component.replace(bulk_writer=writer)
        component.note = "second"
        await component.replace(bulk_writer=writer, ignore_revision=True)
        await writer.commit()
        stored = await VersionedComponent.get(component.id)
        assert stored is not None
        assert stored.note == "second"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_replace_of_a_row_deleted_elsewhere_raises(way: str) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        other = await VersionedComponent.get(component.id)
        assert other is not None
        await other.delete()
        component.note = "mine"
        writer = BulkWriter()
        await component.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, component)
        assert await VersionedComponent.get(component.id) is None


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_a_stale_linked_component_in_a_write_cascade_raises(
    way: str,
) -> None:
    async with init(VersionedComponent, Assembly) as env:
        await configure_send_way(env.client, way, VersionedComponent, Assembly)
        component = await VersionedComponent(note="initial").insert()
        assembly = await Assembly(label="v1", component=component).insert()
        await _move_concurrently(component)
        component.note = "mine"
        assembly.label = "v2"
        writer = BulkWriter()
        await assembly.save(link_rule=WriteRules.WRITE, bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, component)
        stored_component = await VersionedComponent.get(component.id)
        assert stored_component is not None
        assert stored_component.note == "other"


@pytest.mark.replica_set
@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_revision_conflict_in_a_transaction_rolls_back_other_writes(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await require_replica_set(env.client)
        await configure_send_way(env.client, way, VersionedComponent)
        stale = await VersionedComponent(note="initial").insert()
        fresh = await VersionedComponent(note="initial").insert()
        await _move_concurrently(stale)
        stale.note = "mine"
        fresh.note = "mine"
        async with env.client.start_session() as session:
            writer = BulkWriter(session=session)
            await stale.replace(bulk_writer=writer)
            await fresh.replace(bulk_writer=writer)
            with pytest.raises(RevisionConflictError) as caught:
                async with await session.start_transaction():
                    await writer.commit()
        _assert_revision_conflict(caught.value, stale)
        stored_stale = await VersionedComponent.get(stale.id)
        stored_fresh = await VersionedComponent.get(fresh.id)
        assert stored_stale is not None
        assert stored_fresh is not None
        assert stored_stale.note == "other"
        assert stored_fresh.note == "initial"


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_chained_revision_checked_writes_to_same_row_commit(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        component = await VersionedComponent(note="initial").insert()
        second = await VersionedComponent.get(component.id)
        assert second is not None
        writer = BulkWriter()
        component.note = "step-1"
        await component.replace(bulk_writer=writer)
        first_after = writer._entries[0].after
        assert first_after is not None
        assert first_after.revision is not None
        second.beanie_revision_id = first_after.revision
        second.note = "step-2"
        await second.replace(bulk_writer=writer)
        await writer.commit()
        stored = await VersionedComponent.get(component.id)
        assert stored is not None
        assert stored.note == "step-2"
        assert AFTER_REPLACE_SEEN == ["step-1", "step-2"]
        assert (
            stored.beanie_state.revision_id == second.beanie_state.revision_id
        )


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_stale_checked_write_before_fresh_checked_write_raises(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        stale = await VersionedComponent(note="initial").insert()
        await _move_concurrently(stale)
        fresh = await VersionedComponent.get(stale.id)
        assert fresh is not None
        stale.note = "mine-stale"
        fresh.note = "mine-fresh"
        writer = BulkWriter()
        await stale.replace(bulk_writer=writer)
        await fresh.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, stale)
        stored = await VersionedComponent.get(stale.id)
        assert stored is not None
        assert stored.note == "mine-fresh"
        assert AFTER_REPLACE_SEEN == ["mine-fresh"]


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_checked_writes_from_same_revision_flag_second_as_conflict(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        first = await VersionedComponent(note="initial").insert()
        second = await VersionedComponent.get(first.id)
        assert second is not None
        old_revision = second.beanie_state.revision_id
        first.note = "first"
        second.note = "second"
        writer = BulkWriter()
        await first.replace(bulk_writer=writer)
        await second.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, second)
        stored = await VersionedComponent.get(first.id)
        assert stored is not None
        assert stored.note == "first"
        assert AFTER_REPLACE_SEEN == ["first"]
        assert (
            first.beanie_state.revision_id == stored.beanie_state.revision_id
        )
        assert second.beanie_state.revision_id == old_revision


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_two_stale_chained_checked_writes_both_fail_with_conflict(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        first = await VersionedComponent(note="initial").insert()
        second = await VersionedComponent.get(first.id)
        assert second is not None
        await _move_concurrently(first)
        writer = BulkWriter()
        first.note = "step-1"
        await first.replace(bulk_writer=writer)
        first_after = writer._entries[0].after
        assert first_after is not None
        assert first_after.revision is not None
        second.beanie_revision_id = first_after.revision
        second.note = "step-2"
        await second.replace(bulk_writer=writer)
        with pytest.raises(RevisionConflictError) as caught:
            await writer.commit()
        _assert_revision_conflict(caught.value, first)
        stored = await VersionedComponent.get(first.id)
        assert stored is not None
        assert stored.note == "other"
        assert AFTER_REPLACE_SEEN == []


@pytest.mark.parametrize("way", ["client_bulk_write", "queues"])
async def test_chained_revision_checked_updates_to_same_row_commit(
    way: str,
) -> None:
    async with init(VersionedComponent) as env:
        await configure_send_way(env.client, way, VersionedComponent)
        first = await VersionedComponent(note="initial").insert()
        second = await VersionedComponent.get(first.id)
        assert second is not None
        writer = BulkWriter()
        await first.update({"$set": {"note": "step-1"}}, bulk_writer=writer)
        first_after = writer._entries[0].after
        assert first_after is not None
        assert first_after.revision is not None
        second.beanie_revision_id = first_after.revision
        await second.update({"$set": {"note": "step-2"}}, bulk_writer=writer)
        await writer.commit()
        stored = await VersionedComponent.get(first.id)
        assert stored is not None
        assert stored.note == "step-2"
        assert (
            stored.beanie_state.revision_id == second.beanie_state.revision_id
        )

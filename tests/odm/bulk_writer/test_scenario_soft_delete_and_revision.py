"""Scenario tests for BulkWriter with soft-delete and revision conflicts,
write-path parity across save/replace/save_changes/BulkWriter, and empty
bulk/insert_many no-ops (odm-core.md ODM-47, ODM-72, ODM-81)."""

import pytest

from beanie import Document
from beanie.actions import (
    Replace,
    Save,
    SaveChanges,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError, RevisionConflictError
from tests.support.database import init

pytestmark = pytest.mark.scenario

HOOK_EVENTS: list[str] = []


class SoftRevisedItem(Document):
    label: str
    quantity: int = 0

    class Settings:
        use_soft_delete = True
        use_revision = True


class LedgerEntry(Document):
    code: str
    amount: int
    memo: str | None = None

    class Settings:
        use_revision = True
        use_state_management = True
        keep_nulls = False

    @before_event(Save)
    def before_save(self) -> None:
        HOOK_EVENTS.append(f"before_save:{self.code}")

    @after_event(Save)
    def after_save(self) -> None:
        HOOK_EVENTS.append(f"after_save:{self.code}")

    @before_event(Replace)
    def before_replace(self) -> None:
        HOOK_EVENTS.append(f"before_replace:{self.code}")

    @after_event(Replace)
    def after_replace(self) -> None:
        HOOK_EVENTS.append(f"after_replace:{self.code}")

    @before_event(SaveChanges)
    def before_save_changes(self) -> None:
        HOOK_EVENTS.append(f"before_save_changes:{self.code}")

    @after_event(SaveChanges)
    def after_save_changes(self) -> None:
        HOOK_EVENTS.append(f"after_save_changes:{self.code}")


class PlainNote(Document):
    title: str


async def test_bulk_writer_soft_delete_and_stale_revision_conflict() -> None:
    async with init(SoftRevisedItem):
        first = await SoftRevisedItem(label="first", quantity=1).insert()
        second = await SoftRevisedItem(label="second", quantity=2).insert()
        second_stale = await SoftRevisedItem.get(second.id)
        assert second_stale is not None

        second.quantity = 20
        await second.save()

        writer = BulkWriter()
        await first.delete(bulk_writer=writer)
        await writer.commit()

        assert (
            await SoftRevisedItem.find(
                SoftRevisedItem.id == first.id
            ).to_list()
            == []
        )
        soft_deleted = await SoftRevisedItem.get(first.id, with_deleted=True)
        assert soft_deleted is not None
        assert soft_deleted.beanie_state.deleted_at is not None

        second_stale.quantity = 99
        conflict_writer = BulkWriter()
        await second_stale.replace(bulk_writer=conflict_writer)
        with pytest.raises(RevisionConflictError) as caught:
            await conflict_writer.commit()
        assert "ignore_revision=True" in caught.value.beanie_hint

        reloaded_second = await SoftRevisedItem.get(second.id)
        assert reloaded_second is not None
        assert reloaded_second.quantity == 20


async def test_write_paths_parity_revision_keep_nulls_and_hooks() -> None:
    HOOK_EVENTS.clear()
    async with init(LedgerEntry):
        via_save = await LedgerEntry(code="s", amount=1, memo="note").insert()
        via_replace = await LedgerEntry(
            code="r", amount=1, memo="note"
        ).insert()
        via_changes = await LedgerEntry(
            code="c", amount=1, memo="note"
        ).insert()
        via_bulk = await LedgerEntry(code="b", amount=1, memo="note").insert()

        async def _rev(doc: LedgerEntry) -> object:
            raw = await LedgerEntry.find_one(LedgerEntry.id == doc.id).raw()
            assert raw is not None
            return raw["_revision_id"]

        rev_save_0 = await _rev(via_save)
        rev_replace_0 = await _rev(via_replace)
        rev_changes_0 = await _rev(via_changes)
        rev_bulk_0 = await _rev(via_bulk)

        # (a) save()
        HOOK_EVENTS.clear()
        via_save.amount = 2
        via_save.memo = None
        await via_save.save()
        assert HOOK_EVENTS == ["before_save:s", "after_save:s"]
        raw_save = await LedgerEntry.find_one(
            LedgerEntry.id == via_save.id
        ).raw()
        assert raw_save is not None
        assert raw_save["_revision_id"] != rev_save_0
        assert raw_save["amount"] == 2
        assert "memo" not in raw_save

        # (b) replace()
        HOOK_EVENTS.clear()
        via_replace.amount = 2
        via_replace.memo = None
        await via_replace.replace()
        assert HOOK_EVENTS == ["before_replace:r", "after_replace:r"]
        raw_replace = await LedgerEntry.find_one(
            LedgerEntry.id == via_replace.id
        ).raw()
        assert raw_replace is not None
        assert raw_replace["_revision_id"] != rev_replace_0
        assert raw_replace["amount"] == 2
        assert "memo" not in raw_replace

        # (c) save_changes()
        HOOK_EVENTS.clear()
        via_changes.amount = 2
        via_changes.memo = None
        await via_changes.save_changes()
        assert HOOK_EVENTS == ["before_save_changes:c", "after_save_changes:c"]
        raw_changes = await LedgerEntry.find_one(
            LedgerEntry.id == via_changes.id
        ).raw()
        assert raw_changes is not None
        assert raw_changes["_revision_id"] != rev_changes_0
        assert raw_changes["amount"] == 2
        assert "memo" not in raw_changes

        # (d) BulkWriter
        HOOK_EVENTS.clear()
        via_bulk.amount = 2
        via_bulk.memo = None
        writer = BulkWriter()
        await via_bulk.replace(bulk_writer=writer)
        assert HOOK_EVENTS == ["before_replace:b"]
        await writer.commit()
        assert HOOK_EVENTS == ["before_replace:b", "after_replace:b"]
        raw_bulk = await LedgerEntry.find_one(
            LedgerEntry.id == via_bulk.id
        ).raw()
        assert raw_bulk is not None
        assert raw_bulk["_revision_id"] != rev_bulk_0
        assert raw_bulk["amount"] == 2
        assert "memo" not in raw_bulk


async def test_empty_insert_many_refusal_and_empty_bulk_writer_no_op() -> None:
    async with init(PlainNote):
        with pytest.raises(QueryError) as caught:
            await PlainNote.insert_many([])
        assert str(caught.value) == "insert_many needs at least one document"
        assert "at least one document" in caught.value.beanie_hint

        async with BulkWriter():
            pass
        assert await PlainNote.count() == 0

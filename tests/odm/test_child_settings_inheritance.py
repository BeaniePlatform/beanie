"""Red tests for #1335 A (U1-028, row 1090 A): a Document subclass with its
own `class Settings:` inherits `use_soft_delete`, `use_revision`,
`use_state_management`, and `validate_on_save` unless explicitly overridden."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from beanie import Document, View
from beanie.exceptions import RevisionConflictError
from tests.support.database import init

pytestmark = pytest.mark.feature


# ---------------------------------------------------------------------------
# Plain (non-family) subclass with its own inner `class Settings:`
# ---------------------------------------------------------------------------


class GuardedRecord(Document):
    title: str
    priority: int = 0

    class Settings:
        name = "guarded_records"
        use_soft_delete = True
        use_revision = True
        use_state_management = True
        validate_on_save = True


class ChildRecord(GuardedRecord):
    category: str = "general"

    class Settings:
        name = "child_records"


class PartialOptOutChildRecord(GuardedRecord):
    category: str = "ephemeral"

    class Settings:
        name = "partial_opt_out_child_records"
        use_soft_delete = False
        use_revision = False


# ---------------------------------------------------------------------------
# Multi-level inheritance (nearer ancestor wins per key)
# ---------------------------------------------------------------------------


class BaseLedger(Document):
    label: str

    class Settings:
        name = "base_ledgers"
        use_soft_delete = True
        use_revision = True


class MidLedger(BaseLedger):
    region: str = "eu"

    class Settings:
        name = "mid_ledgers"
        use_revision = False
        use_state_management = True


class LeafLedger(MidLedger):
    note: str = ""

    class Settings:
        name = "leaf_ledgers"
        validate_on_save = True


class LedgerSummaryView(View):
    label: str

    class Settings:
        name = "ledger_summary_view"
        source = BaseLedger
        pipeline = [{"$project": {"label": 1}}]


# ---------------------------------------------------------------------------
# Class family (`is_root = True`) child with its own `class Settings:`
# ---------------------------------------------------------------------------


class RootEntry(Document):
    title: str
    score: int = 1

    class Settings:
        name = "family_entries"
        is_root = True
        use_soft_delete = True
        use_revision = True
        use_state_management = True
        validate_on_save = True


class SpecialEntry(RootEntry):
    tag: str = "special"

    class Settings:
        class_value = "special"


class HardDeleteEntry(RootEntry):
    tag: str = "hard"

    class Settings:
        class_value = "hard"
        use_soft_delete = False


class SilentMidEntry(RootEntry):
    region: str = "us"


class GapLeafEntry(SilentMidEntry):
    note: str = ""

    class Settings:
        class_value = "gap_leaf"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_plain_subclass_with_own_settings_inherits_safety_flags() -> (
    None
):
    async with init(GuardedRecord, ChildRecord):
        settings = ChildRecord.beanie_model.settings
        assert settings.use_soft_delete is True
        assert settings.use_revision is True
        assert settings.use_state_management is True
        assert settings.validate_on_save is True

        # 1. State management works on the child.
        item = await ChildRecord(title="first", priority=1).insert()
        assert item.beanie_state.is_changed is False
        item.title = "updated"
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"title": "updated"}

        # 2. Validate on save works on the child.
        object.__setattr__(item, "priority", "not-an-int")
        with pytest.raises(ValidationError):
            await item.save()
        object.__setattr__(item, "priority", 2)
        await item.save()

        # 3. Revision conflict detection works on the child.
        stale = await ChildRecord.get(item.id)
        fresh = await ChildRecord.get(item.id)
        assert stale is not None
        assert fresh is not None
        fresh.title = "fresh-write"
        await fresh.save()
        stale.title = "stale-write"
        with pytest.raises(RevisionConflictError):
            await stale.save()

        # 4. Soft delete keeps the row in MongoDB with _deleted_at set.
        await fresh.delete()
        assert await ChildRecord.get(fresh.id) is None
        raw = await ChildRecord.get_pymongo_collection().find_one(
            {"_id": fresh.id}
        )
        assert raw is not None
        assert raw.get("_deleted_at") is not None


async def test_child_initialized_alone_and_before_parent_inherits_safety_flags() -> (
    None
):
    # Child initialized completely alone (parent never passed to init).
    async with init(ChildRecord):
        solo = ChildRecord.beanie_model.settings
        assert solo.use_soft_delete is True
        assert solo.use_revision is True
        assert solo.use_state_management is True
        assert solo.validate_on_save is True

        doc = await ChildRecord(title="solo", priority=3).insert()
        await doc.delete()
        assert await ChildRecord.get(doc.id) is None
        raw = await ChildRecord.get_pymongo_collection().find_one(
            {"_id": doc.id}
        )
        assert raw is not None
        assert raw.get("_deleted_at") is not None

    # Child listed before parent in init(...).
    async with init(ChildRecord, GuardedRecord):
        ordered = ChildRecord.beanie_model.settings
        assert ordered.use_soft_delete is True
        assert ordered.use_revision is True
        assert ordered.use_state_management is True
        assert ordered.validate_on_save is True


async def test_plain_subclass_explicit_opt_out_keeps_unoverridden_flags() -> (
    None
):
    async with init(PartialOptOutChildRecord):
        settings = PartialOptOutChildRecord.beanie_model.settings
        # Explicitly overridden to False:
        assert settings.use_soft_delete is False
        assert settings.use_revision is False
        # Not overridden: inherited as True from GuardedRecord:
        assert settings.use_state_management is True
        assert settings.validate_on_save is True

        # State management inherited, hard delete overridden.
        item = await PartialOptOutChildRecord(
            title="temp", priority=1
        ).insert()
        item.title = "temp-2"
        assert item.beanie_state.is_changed is True
        await item.save()
        await item.delete()
        raw = await PartialOptOutChildRecord.get_pymongo_collection().find_one(
            {"_id": item.id}
        )
        assert raw is None


async def test_multilevel_inheritance_merges_settings_nearest_wins() -> None:
    # Grandchild initialized alone (neither BaseLedger nor MidLedger passed).
    async with init(LeafLedger):
        solo_leaf = LeafLedger.beanie_model.settings
        assert solo_leaf.use_soft_delete is True
        assert solo_leaf.use_revision is False
        assert solo_leaf.use_state_management is True
        assert solo_leaf.validate_on_save is True

    # Full hierarchy initialized together.
    async with init(BaseLedger, MidLedger, LeafLedger):
        mid = MidLedger.beanie_model.settings
        assert mid.use_soft_delete is True
        assert mid.use_revision is False
        assert mid.use_state_management is True
        assert mid.validate_on_save is False

        leaf = LeafLedger.beanie_model.settings
        assert leaf.use_soft_delete is True
        assert leaf.use_revision is False
        assert leaf.use_state_management is True
        assert leaf.validate_on_save is True

        # Soft delete inherited from BaseLedger through MidLedger.
        doc = await LeafLedger(label="l1").insert()
        await doc.delete()
        assert await LeafLedger.get(doc.id) is None
        raw = await LeafLedger.get_pymongo_collection().find_one(
            {"_id": doc.id}
        )
        assert raw is not None
        assert raw.get("_deleted_at") is not None

    # Intermediate ancestor without its own Settings is skipped cleanly, and
    # View initialization skips Document-only Settings inheritance.
    async with init(RootEntry, GapLeafEntry, BaseLedger, LedgerSummaryView):
        gap = GapLeafEntry.beanie_model.settings
        assert gap.use_soft_delete is True
        assert gap.use_revision is True
        assert gap.use_state_management is True
        assert gap.validate_on_save is True


async def test_family_child_with_own_settings_inherits_safety_flags() -> None:
    # Family child listed before root in init(...).
    async with init(SpecialEntry, HardDeleteEntry, RootEntry):
        special = SpecialEntry.beanie_model.settings
        assert special.use_soft_delete is True
        assert special.use_revision is True
        assert special.use_state_management is True
        assert special.validate_on_save is True

        hard = HardDeleteEntry.beanie_model.settings
        assert hard.use_soft_delete is False
        assert hard.use_revision is True
        assert hard.use_state_management is True
        assert hard.validate_on_save is True

        # Family child with inherited soft delete keeps its row on delete().
        doc = await SpecialEntry(title="s1").insert()
        await doc.delete()
        assert await SpecialEntry.get(doc.id) is None
        raw = await SpecialEntry.get_pymongo_collection().find_one(
            {"_id": doc.id}
        )
        assert raw is not None
        assert raw.get("_deleted_at") is not None

        # Family child that opted out of soft delete removes its row.
        ephemeral = await HardDeleteEntry(title="h1").insert()
        await ephemeral.delete()
        raw_hard = await HardDeleteEntry.get_pymongo_collection().find_one(
            {"_id": ephemeral.id}
        )
        assert raw_hard is None

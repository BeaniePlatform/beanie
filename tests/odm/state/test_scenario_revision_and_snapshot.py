"""Scenario tests for revision conflicts and recovery, stale save_changes /
delete / ignore_revision, immutable saved_state snapshots, dotted/dollar
dict keys in save_changes, and concurrent revision races
(odm-core.md ODM-51, ODM-52, ODM-66, ODM-77, ODM-79)."""

import asyncio
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import (
    BeanieError,
    RevisionConflictError,
    SnapshotChangeError,
)
from tests.support.database import init

pytestmark = pytest.mark.scenario


class WarehouseItem(Document):
    sku: str
    quantity: int

    class Settings:
        use_revision = True
        use_state_management = True


class Ledger(Document):
    code: str
    balance: int

    class Settings:
        use_revision = True
        use_state_management = True


class Basket(Document):
    label: str
    inner: dict[str, Any]
    items: list[int]

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class ConfigEntry(Document):
    meta: dict[str, int]

    class Settings:
        use_state_management = True


class ConcurrentEntry(Document):
    note: str

    class Settings:
        use_revision = True


async def test_stale_replace_conflict_and_refresh_recovery() -> None:
    async with init(WarehouseItem):
        item = await WarehouseItem(sku="SKU-1", quantity=10).insert()
        stale = await WarehouseItem.get(item.id)
        assert stale is not None

        await item.update({"$set": {"quantity": 20}})

        stale.quantity = 30
        with pytest.raises(RevisionConflictError) as caught:
            await stale.replace()
        assert caught.value.document_id == item.id
        assert "ignore_revision=True" in caught.value.beanie_hint

        await stale.refresh()
        assert stale.quantity == 20
        stale.quantity = 35
        await stale.save()

        reloaded = await WarehouseItem.get(item.id)
        assert reloaded is not None
        assert reloaded.quantity == 35


async def test_stale_save_changes_delete_and_ignore_revision_override() -> (
    None
):
    async with init(Ledger):
        ledger = await Ledger(code="L-1", balance=100).insert()
        stale_save = await Ledger.get(ledger.id)
        stale_delete = await Ledger.get(ledger.id)
        assert stale_save is not None
        assert stale_delete is not None

        ledger.balance = 150
        await ledger.save()
        raw_after_update = await Ledger.find_one(Ledger.id == ledger.id).raw()
        assert raw_after_update is not None
        rev_after_update = raw_after_update["_revision_id"]

        stale_save.balance = 200
        with pytest.raises(RevisionConflictError) as caught:
            await stale_save.save_changes()
        assert caught.value.document_id == ledger.id
        assert "ignore_revision=True" in caught.value.beanie_hint

        # Force write through with ignore_revision=True and verify revision rotates
        await stale_save.save_changes(ignore_revision=True)
        raw_after_force = await Ledger.find_one(Ledger.id == ledger.id).raw()
        assert raw_after_force is not None
        assert raw_after_force["balance"] == 200
        assert raw_after_force["_revision_id"] != rev_after_update

        # Delete from stale handle removes the document per delete contract
        await stale_delete.delete()
        assert await Ledger.get(ledger.id) is None


async def test_saved_state_snapshot_mutations_raise_snapshot_change_error() -> (
    None
):
    async with init(Basket):
        basket = await Basket(label="a", inner={"k": 1}, items=[1, 2]).insert()
        basket.label = "b"
        await basket.save()

        snapshot = basket.beanie_state.saved_state
        assert snapshot is not None

        with pytest.raises(SnapshotChangeError) as top_err:
            snapshot["label"] = "x"
        assert isinstance(top_err.value, BeanieError)
        assert "beanie_state.saved_state" in str(top_err.value)
        assert "read-only" in str(top_err.value)
        assert "copy.deepcopy(...)" in top_err.value.beanie_hint

        with pytest.raises(SnapshotChangeError) as nested_err:
            snapshot["inner"]["k"] = 9
        assert "beanie_state.saved_state" in str(nested_err.value)
        assert "read-only" in str(nested_err.value)
        assert "copy.deepcopy(...)" in nested_err.value.beanie_hint

        with pytest.raises(SnapshotChangeError) as list_err:
            snapshot["items"].append(3)
        assert "beanie_state.saved_state" in str(list_err.value)
        assert "read-only" in str(list_err.value)
        assert "copy.deepcopy(...)" in list_err.value.beanie_hint

        assert basket.beanie_state.saved_state["label"] == "b"
        assert basket.beanie_state.saved_state["inner"] == {"k": 1}
        assert basket.beanie_state.saved_state["items"] == [1, 2]


async def test_save_changes_preserves_literal_dotted_and_dollar_dict_keys() -> (
    None
):
    async with init(ConfigEntry):
        entry = await ConfigEntry(meta={"a.b": 1, "$tag": 2}).insert()

        entry.meta["a.b"] = 3
        entry.meta["$tag"] = 4
        entry.meta["c.d"] = 5
        await entry.save_changes()

        reloaded = await ConfigEntry.get(entry.id)
        assert reloaded is not None
        assert reloaded.meta == {"a.b": 3, "$tag": 4, "c.d": 5}

        raw = await ConfigEntry.find_one(ConfigEntry.id == entry.id).raw()
        assert raw is not None
        assert raw["meta"] == {"a.b": 3, "$tag": 4, "c.d": 5}
        assert "a" not in raw["meta"]
        assert "c" not in raw["meta"]


async def test_concurrent_revision_saves_allow_exactly_one_winner() -> None:
    async with init(ConcurrentEntry):
        entry = await ConcurrentEntry(note="start").insert()
        handle_a = await ConcurrentEntry.get(entry.id)
        handle_b = await ConcurrentEntry.get(entry.id)
        assert handle_a is not None
        assert handle_b is not None

        async def _save_with(handle: ConcurrentEntry, label: str) -> str:
            handle.note = label
            await handle.save()
            return label

        results = await asyncio.gather(
            _save_with(handle_a, "writer-a"),
            _save_with(handle_b, "writer-b"),
            return_exceptions=True,
        )
        winners = [r for r in results if isinstance(r, str)]
        conflicts = [
            r for r in results if isinstance(r, RevisionConflictError)
        ]
        assert len(winners) == 1
        assert len(conflicts) == 1
        assert "ignore_revision=True" in conflicts[0].beanie_hint

        final_doc = await ConcurrentEntry.get(entry.id)
        assert final_doc is not None
        assert final_doc.note == winners[0]

"""A write queued on a `BulkWriter` captures its saved-state baseline from what
was queued (as a deep snapshot), not from the in-memory object at `commit()`
time: edits made between queueing and `commit()` — including in-place mutations
to nested lists, dicts, and models — stay marked as unsaved changes and are
written by the next `save_changes()`. The baseline is not applied until commit
succeeds."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import RevisionConflictError
from tests.support.database import init

pytestmark = pytest.mark.feature


class SpecPart(BaseModel):
    weight: int = 1


class CatalogItem(Document):
    title: str = "mug"
    price: float = 1.0
    tags: list[str] = Field(default_factory=list)
    meta: dict[str, int] = Field(default_factory=dict)
    spec: SpecPart = Field(default_factory=SpecPart)

    class Settings:
        use_state_management = True


class TrackedItem(Document):
    title: str = "mug"
    price: float = 1.0

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class VersionedItem(Document):
    title: str = "mug"
    price: float = 1.0

    class Settings:
        use_state_management = True
        use_revision = True


async def test_save_queued_on_bulk_writer_keeps_queued_baseline_when_edited_before_commit() -> (
    None
):
    async with init(CatalogItem):
        item = await CatalogItem(title="mug", price=1.0).insert()
        item.price = 1.5
        async with BulkWriter() as writer:
            await item.save(bulk_writer=writer)
            assert item.beanie_state.saved_state is not None
            assert item.beanie_state.saved_state["price"] == 1.0
            item.price = 2.0

        stored_after_commit = await CatalogItem.get(item.id)
        assert stored_after_commit is not None
        assert stored_after_commit.price == 1.5
        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.5
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"price": 2.0}

        saved = await item.save_changes()
        assert saved is item
        assert item.beanie_state.is_changed is False
        stored_after_save_changes = await CatalogItem.get(item.id)
        assert stored_after_save_changes is not None
        assert stored_after_save_changes.price == 2.0


async def test_queued_baseline_is_deep_snapshot_isolated_from_nested_mutations() -> (
    None
):
    async with init(CatalogItem):
        item = await CatalogItem(
            title="mug",
            price=1.0,
            tags=["ceramic"],
            meta={"stock": 1},
            spec=SpecPart(weight=10),
        ).insert()

        item.tags.append("glazed")
        item.meta["stock"] = 5
        item.spec.weight = 15

        async with BulkWriter() as writer:
            await item.save(bulk_writer=writer)
            assert item.beanie_state.saved_state is not None
            assert item.beanie_state.saved_state["tags"] == ["ceramic"]
            assert item.beanie_state.saved_state["meta"] == {"stock": 1}
            assert item.beanie_state.saved_state["spec"] == {"weight": 10}

            # Mutate nested containers and embedded model in place after queueing
            item.tags.append("limited")
            item.meta["stock"] = 9
            item.spec.weight = 25

        stored_after_commit = await CatalogItem.get(item.id)
        assert stored_after_commit is not None
        assert stored_after_commit.tags == ["ceramic", "glazed"]
        assert stored_after_commit.meta == {"stock": 5}
        assert stored_after_commit.spec.weight == 15

        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["tags"] == ["ceramic", "glazed"]
        assert item.beanie_state.saved_state["meta"] == {"stock": 5}
        assert item.beanie_state.saved_state["spec"] == {"weight": 15}
        assert item.beanie_state.is_changed is True

        saved = await item.save_changes()
        assert saved is item
        assert item.beanie_state.is_changed is False
        stored_after_save_changes = await CatalogItem.get(item.id)
        assert stored_after_save_changes is not None
        assert stored_after_save_changes.tags == [
            "ceramic",
            "glazed",
            "limited",
        ]
        assert stored_after_save_changes.meta == {"stock": 9}
        assert stored_after_save_changes.spec.weight == 25


async def test_replace_queued_on_bulk_writer_keeps_queued_baseline_when_edited_before_commit() -> (
    None
):
    async with init(CatalogItem):
        item = await CatalogItem(title="mug", price=1.0).insert()
        item.price = 1.5
        async with BulkWriter() as writer:
            await item.replace(bulk_writer=writer)
            item.price = 2.0

        stored_after_commit = await CatalogItem.get(item.id)
        assert stored_after_commit is not None
        assert stored_after_commit.price == 1.5
        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.5
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"price": 2.0}

        saved = await item.save_changes()
        assert saved is item
        stored_after_save_changes = await CatalogItem.get(item.id)
        assert stored_after_save_changes is not None
        assert stored_after_save_changes.price == 2.0


async def test_insert_one_queued_on_bulk_writer_keeps_queued_baseline_when_edited_before_commit() -> (
    None
):
    async with init(CatalogItem):
        item = CatalogItem(title="mug", price=1.5)
        async with BulkWriter() as writer:
            await CatalogItem.insert_one(item, bulk_writer=writer)
            assert item.beanie_state.saved_state is None
            item.price = 2.0

        stored_after_commit = await CatalogItem.get(item.id)
        assert stored_after_commit is not None
        assert stored_after_commit.price == 1.5
        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.5
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"price": 2.0}

        saved = await item.save_changes()
        assert saved is item
        stored_after_save_changes = await CatalogItem.get(item.id)
        assert stored_after_save_changes is not None
        assert stored_after_save_changes.price == 2.0


async def test_save_changes_queued_on_bulk_writer_keeps_queued_baseline_when_edited_before_commit() -> (
    None
):
    async with init(CatalogItem):
        item = await CatalogItem(title="mug", price=1.0).insert()
        item.price = 1.5
        async with BulkWriter() as writer:
            await item.save_changes(bulk_writer=writer)
            item.price = 2.0

        stored_after_commit = await CatalogItem.get(item.id)
        assert stored_after_commit is not None
        assert stored_after_commit.price == 1.5
        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.5
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"price": 2.0}

        saved = await item.save_changes()
        assert saved is item
        stored_after_save_changes = await CatalogItem.get(item.id)
        assert stored_after_save_changes is not None
        assert stored_after_save_changes.price == 2.0


async def test_queued_save_records_previous_saved_state_from_queued_snapshot() -> (
    None
):
    async with init(TrackedItem):
        item = await TrackedItem(title="mug", price=1.0).insert()
        item.price = 1.5
        async with BulkWriter() as writer:
            await item.save(bulk_writer=writer)
            item.price = 2.0

        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.previous_saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.5
        assert item.beanie_state.previous_saved_state["price"] == 1.0
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"price": 2.0}


async def test_queued_update_keeps_pre_edit_baseline_when_edited_before_commit() -> (
    None
):
    async with init(CatalogItem):
        item = await CatalogItem(title="mug", price=1.0).insert()
        async with BulkWriter() as writer:
            await item.update({"$set": {"title": "cup"}}, bulk_writer=writer)
            item.price = 2.0

        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.0
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"price": 2.0}


async def test_discarded_or_aborted_bulk_writer_keeps_pre_queue_baseline() -> (
    None
):
    async with init(CatalogItem):
        item = await CatalogItem(title="mug", price=1.0).insert()
        item.price = 1.5

        writer = BulkWriter()
        await item.save(bulk_writer=writer)
        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.0

        writer.operations.clear()
        assert item.beanie_state.saved_state["price"] == 1.0
        assert item.beanie_state.is_changed is True

        async def abort_writer() -> None:
            async with BulkWriter() as aborting_writer:
                await item.save(bulk_writer=aborting_writer)
                raise RuntimeError("abort")

        with pytest.raises(RuntimeError, match="abort"):
            await abort_writer()

        assert item.beanie_state.saved_state["price"] == 1.0
        assert item.beanie_state.is_changed is True


async def test_failed_commit_does_not_overwrite_saved_baseline() -> None:
    async with init(VersionedItem):
        item = await VersionedItem(title="mug", price=1.0).insert()
        other = await VersionedItem.get(item.id)
        assert other is not None
        other.price = 9.0
        await other.save()

        item.price = 1.5
        writer = BulkWriter()
        await item.replace(bulk_writer=writer)
        item.price = 2.0

        with pytest.raises(RevisionConflictError):
            await writer.commit()

        assert item.beanie_state.saved_state is not None
        assert item.beanie_state.saved_state["price"] == 1.0
        assert item.beanie_state.is_changed is True
        assert item.beanie_state.changes() == {"price": 2.0}

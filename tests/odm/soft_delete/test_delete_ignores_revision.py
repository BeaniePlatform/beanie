"""Soft `delete()` and `restore()` do not check `revision_id` (matching hard
`delete()` and docs/odm/revision.md), while still writing a new revision on
each mark change."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from tests.support.database import init

pytestmark = pytest.mark.feature


class VersionedRecord(Document):
    title: str

    class Settings:
        use_soft_delete = True
        use_revision = True


@pytest.fixture
async def database():
    async with init(VersionedRecord) as database:
        yield database


async def test_soft_delete_on_stale_copy_ignores_revision_and_writes_new_revision(
    database,
):
    saved = await VersionedRecord(title="v1").insert()
    fresh = await VersionedRecord.get(saved.id)
    stale = await VersionedRecord.get(saved.id)
    assert fresh is not None
    assert stale is not None

    fresh.title = "v2"
    await fresh.save()
    revision_after_save = fresh.beanie_state.revision_id
    assert revision_after_save is not None
    assert stale.beanie_state.revision_id != revision_after_save

    result = await stale.delete()
    assert result is not None
    assert result.deleted_count == 1
    assert stale.is_deleted()
    assert await VersionedRecord.get(saved.id) is None

    marked = await VersionedRecord.get(saved.id, with_deleted=True)
    assert marked is not None
    assert marked.is_deleted()
    assert marked.beanie_state.revision_id is not None
    assert marked.beanie_state.revision_id != revision_after_save


async def test_restore_on_stale_copy_ignores_revision_and_writes_new_revision(
    database,
):
    saved = await VersionedRecord(title="v1").insert()
    await saved.delete()

    fresh = await VersionedRecord.get(saved.id, with_deleted=True)
    stale = await VersionedRecord.get(saved.id, with_deleted=True)
    assert fresh is not None
    assert stale is not None

    fresh.title = "v2"
    await fresh.save(with_deleted=True)
    revision_after_save = fresh.beanie_state.revision_id
    assert revision_after_save is not None
    assert stale.beanie_state.revision_id != revision_after_save

    await stale.restore()
    assert not stale.is_deleted()

    restored = await VersionedRecord.get(saved.id)
    assert restored is not None
    assert not restored.is_deleted()
    assert restored.beanie_state.revision_id is not None
    assert restored.beanie_state.revision_id != revision_after_save


async def test_soft_delete_with_bulk_writer_on_stale_copy_ignores_revision(
    database,
):
    saved = await VersionedRecord(title="v1").insert()
    fresh = await VersionedRecord.get(saved.id)
    stale = await VersionedRecord.get(saved.id)
    assert fresh is not None
    assert stale is not None

    fresh.title = "v2"
    await fresh.save()
    revision_after_save = fresh.beanie_state.revision_id

    async with BulkWriter() as writer:
        await stale.delete(bulk_writer=writer)

    assert await VersionedRecord.get(saved.id) is None
    marked = await VersionedRecord.get(saved.id, with_deleted=True)
    assert marked is not None
    assert marked.is_deleted()
    assert marked.beanie_state.revision_id != revision_after_save

"""Characterization test for BEANI-2359 F6 (decision 1114 A): a rolled-back
raw PyMongo transaction does not auto-revert in-memory Document fields
(including the soft-delete mark); calling refresh() or Model.get(id) reloads
the live database state."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class Note(Document):
    text: str

    class Settings:
        use_soft_delete = True


async def test_rolled_back_soft_delete_keeps_in_memory_mark_until_refresh_or_get() -> (
    None
):
    async with init(Note) as db:
        note = await Note(text="keep").insert()
        assert note.id is not None

        async def _delete_and_abort() -> None:
            async with (
                db.client.start_session() as session,
                await session.start_transaction(),
            ):
                await note.delete(session=session)
                assert note.is_deleted() is True
                assert note.beanie_state.deleted_at is not None
                raise RuntimeError("abort transaction")

        with pytest.raises(RuntimeError, match="abort transaction"):
            await _delete_and_abort()

        # Raw PyMongo transaction rollback does not revert in-memory fields.
        assert note.is_deleted() is True
        assert note.beanie_state.deleted_at is not None

        # The database row was never marked deleted.
        reloaded = await Note.get(note.id)
        assert reloaded is not None
        assert reloaded.text == "keep"
        assert reloaded.is_deleted() is False
        assert reloaded.beanie_state.deleted_at is None

        # Refreshing the stale in-memory instance reloads the live row.
        await note.refresh()
        assert note.is_deleted() is False
        assert note.beanie_state.deleted_at is None

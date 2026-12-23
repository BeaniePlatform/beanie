"""Partial `insert_many` atomicity: revisions and saved-state marks.

When `insert_many` fails partway through (duplicate unique key), revisions and
saved-state marks are updated only for the rows that the database actually
wrote; refused and unsent rows keep their previous revision and remain unsaved.
"""

from typing import Annotated
from uuid import UUID, uuid4

import pytest
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.exceptions import BeanieError
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature


class CatalogItem(Document):
    code: Annotated[str, Indexed(unique=True)]

    class Settings:
        use_revision = True
        use_state_management = True


async def _stored_revision(item: CatalogItem) -> UUID | None:
    stored = await CatalogItem.get(item.id)
    assert stored is not None
    return stored.beanie_state.revision_id


def _is_saved(item: CatalogItem) -> bool:
    return item.beanie_state.saved_state is not None


def _assert_bulk_write_error(error: BulkWriteError) -> None:
    assert isinstance(error, BeanieError)
    assert str(error) == "bulk write failed (code 65)"
    assert error.beanie_hint == (
        "The database or the driver refused the call. "
        "The error of the driver is in __cause__."
    )


async def test_unordered_refusal_of_the_middle_row_keeps_revisions_of_written_ones() -> (
    None
):
    async with init(CatalogItem):
        await CatalogItem(code="taken").insert()
        previous = uuid4()
        batch = [
            CatalogItem(code="alpha", beanie_revision_id=previous),
            CatalogItem(code="taken", beanie_revision_id=previous),
            CatalogItem(code="gamma", beanie_revision_id=previous),
        ]
        with pytest.raises(BulkWriteError) as caught:
            await CatalogItem.insert_many(batch, ordered=False)
        _assert_bulk_write_error(caught.value)
        assert batch[1].beanie_state.revision_id == previous
        for written in (batch[0], batch[2]):
            assert written.beanie_state.revision_id != previous
            assert written.beanie_state.revision_id == await _stored_revision(
                written
            )
            await written.save()


async def test_ordered_refusal_keeps_revisions_of_rows_before_it_only() -> (
    None
):
    async with init(CatalogItem):
        await CatalogItem(code="taken").insert()
        previous = uuid4()
        batch = [
            CatalogItem(code="alpha", beanie_revision_id=previous),
            CatalogItem(code="taken", beanie_revision_id=previous),
            CatalogItem(code="gamma", beanie_revision_id=previous),
        ]
        with pytest.raises(BulkWriteError) as caught:
            await CatalogItem.insert_many(batch)
        _assert_bulk_write_error(caught.value)
        assert batch[0].beanie_state.revision_id == await _stored_revision(
            batch[0]
        )
        assert batch[0].beanie_state.revision_id != previous
        assert batch[1].beanie_state.revision_id == previous
        assert batch[2].beanie_state.revision_id == previous
        assert await CatalogItem.find(CatalogItem.code == "gamma").count() == 0


async def test_ordered_insert_many_marks_only_rows_before_refusal_as_saved() -> (
    None
):
    async with init(CatalogItem):
        await CatalogItem(code="taken").insert()
        first, refused, unsent = (
            CatalogItem(code="alpha"),
            CatalogItem(code="taken"),
            CatalogItem(code="beta"),
        )
        with pytest.raises(BulkWriteError) as caught:
            await CatalogItem.insert_many([first, refused, unsent])
        _assert_bulk_write_error(caught.value)
        assert await CatalogItem.find(CatalogItem.code == "alpha").count() == 1
        assert _is_saved(first)
        assert first.beanie_state.is_changed is False
        assert not _is_saved(refused)
        assert not _is_saved(unsent)
        assert await CatalogItem.count() == 2


async def test_unordered_insert_many_marks_every_written_row_as_saved() -> (
    None
):
    async with init(CatalogItem):
        await CatalogItem(code="taken").insert()
        refused, first, second = (
            CatalogItem(code="taken"),
            CatalogItem(code="alpha"),
            CatalogItem(code="beta"),
        )
        with pytest.raises(BulkWriteError) as caught:
            await CatalogItem.insert_many(
                [refused, first, second], ordered=False
            )
        _assert_bulk_write_error(caught.value)
        assert _is_saved(first)
        assert _is_saved(second)
        assert not _is_saved(refused)
        assert await CatalogItem.count() == 3


async def test_a_marked_row_can_be_changed_and_saved_after_partial_failure() -> (
    None
):
    async with init(CatalogItem):
        await CatalogItem(code="taken").insert()
        first, refused = (
            CatalogItem(code="alpha"),
            CatalogItem(code="taken"),
        )
        with pytest.raises(BulkWriteError) as caught:
            await CatalogItem.insert_many([first, refused])
        _assert_bulk_write_error(caught.value)
        first.code = "renamed"
        await first.save_changes()
        stored = await CatalogItem.get(first.id)
        assert stored is not None
        assert stored.code == "renamed"

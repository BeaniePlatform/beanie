"""The marks of a document change only after the database answered. A failed
insert keeps the id and the document is not saved; an `insert_many` that
stopped half way marks the rows that were written as saved (state, database)
and leaves the refused and unsent rows as they were."""

from typing import Annotated

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature


class Member(Document):
    name: Annotated[str, Indexed(unique=True)]

    class Settings:
        use_state_management = True
        use_revision = True


@pytest.fixture
async def database():
    async with init(Member) as db:
        yield db


def _saved(document) -> bool:
    return document.beanie_state.saved_state is not None


async def _bulk_insert(ordered, documents):
    async with BulkWriter(ordered=ordered) as writer:
        for document in documents:
            await Member.insert_one(document, bulk_writer=writer)


async def test_a_failed_insert_keeps_the_id_and_the_document_is_not_saved(
    database,
):
    """Mutation: set `document.id = None` in the `finally` of
    persistence.py `insert` when the write failed."""
    await Member(name="taken").insert()
    document = Member(name="taken")
    revision = document.beanie_state.revision_id
    with pytest.raises(BeanieError):
        await document.insert()
    assert document.id is not None
    assert document.beanie_state.revision_id == revision
    assert not _saved(document)
    document.name = "free"
    await document.insert()
    assert _saved(document)
    assert await Member.get(document.id) is not None


async def test_a_failed_insert_leaves_the_state_of_a_loaded_copy_alone(
    database,
):
    """Mutation: in `insert` take `document.beanie_state.snapshot()` before
    the write."""
    await Member(name="taken").insert()
    document = Member(name="taken")
    with pytest.raises(BeanieError):
        await document.insert()
    with pytest.raises(BeanieError, match="saved"):
        document.beanie_state.rollback()


@pytest.mark.parametrize("ordered", [True, False])
async def test_a_bulk_writer_marks_only_the_rows_that_were_written(
    database, ordered
):
    """Mutation: in `run_write` of write_call.py replace the test `if queued:`
    in the baseline step with `if False:`, so the baseline is taken at the
    queueing."""
    await Member(name="taken").insert()
    first, refused, last = (
        Member(name="a"),
        Member(name="taken"),
        Member(name="b"),
    )
    with pytest.raises(BeanieError):
        await _bulk_insert(ordered, [first, refused, last])
    assert _saved(first)
    assert not _saved(refused)
    assert _saved(last) is (not ordered)


async def test_an_ordered_insert_many_marks_the_rows_before_the_refusal(
    database,
):
    await Member(name="taken").insert()
    first, refused, unsent = (
        Member(name="a"),
        Member(name="taken"),
        Member(name="b"),
    )
    with pytest.raises(BeanieError):
        await Member.insert_many([first, refused, unsent])
    assert await Member.find(Member.name == "a").count() == 1
    assert _saved(first)
    assert first.beanie_state.is_changed is False
    assert not _saved(refused)
    assert not _saved(unsent)
    assert await Member.count() == 2


async def test_an_unordered_insert_many_marks_every_row_that_was_written(
    database,
):
    await Member(name="taken").insert()
    refused, first, second = (
        Member(name="taken"),
        Member(name="a"),
        Member(name="b"),
    )
    with pytest.raises(BeanieError):
        await Member.insert_many([refused, first, second], ordered=False)
    assert _saved(first)
    assert _saved(second)
    assert not _saved(refused)
    assert await Member.count() == 3


async def test_a_marked_row_can_be_changed_and_saved_after_the_failure(
    database,
):
    await Member(name="taken").insert()
    first, refused = Member(name="a"), Member(name="taken")
    with pytest.raises(BeanieError):
        await Member.insert_many([first, refused])
    first.name = "renamed"
    await first.save_changes()
    stored = await Member.get(first.id)
    assert stored is not None
    assert stored.name == "renamed"

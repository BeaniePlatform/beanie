"""BEANI-2084: docs/odm/insert.md ("A stale revision on a writer") and
docs/odm/revision.md. The examples of the pages, with the results the pages
promise: a queued write that finds no row with the revision of the document
raises `RevisionConflictError` at `commit()`."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import RevisionConflictError
from beanie.fields import Link, WriteRules


class RbPart(Document):
    note: str = ""

    class Settings:
        name = "doc_rb_part"
        use_revision = True


class RbBox(Document):
    label: str = ""
    part: Link[RbPart] | None = None

    class Settings:
        name = "doc_rb_box"
        use_revision = True


@pytest.fixture
async def models(fresh):
    return await fresh(RbPart, RbBox)


async def _stale_pair():
    part = await RbPart(note="start").insert()
    mine = await RbPart.get(part.id)
    theirs = await RbPart.get(part.id)
    theirs.note = "theirs"
    await theirs.save()
    return mine


async def test_without_a_writer_a_stale_replace_raises(models):
    mine = await _stale_pair()
    mine.note = "mine"
    with pytest.raises(RevisionConflictError):
        await mine.replace()


async def test_with_a_writer_commit_raises_and_the_other_edit_stays(models):
    mine = await _stale_pair()
    mine.note = "mine"
    writer = BulkWriter()
    await mine.replace(bulk_writer=writer)  # queued, nothing is checked yet
    with pytest.raises(RevisionConflictError):
        await writer.commit()
    assert (await RbPart.get(mine.id)).note == "theirs"


async def test_the_operations_before_it_stay_applied(models):
    mine = await _stale_pair()
    mine.note = "mine"
    writer = BulkWriter()
    await RbPart.insert_one(RbPart(note="first"), bulk_writer=writer)
    await mine.replace(bulk_writer=writer)
    with pytest.raises(RevisionConflictError):
        await writer.commit()
    assert await RbPart.find(RbPart.note == "first").count() == 1


async def test_a_transaction_rolls_everything_back(models):
    mine = await _stale_pair()
    mine.note = "mine"

    async def run_in_transaction(session):
        async with await session.start_transaction():
            writer = BulkWriter(session=session)
            await RbPart.insert_one(RbPart(note="first"), bulk_writer=writer)
            await mine.replace(bulk_writer=writer)
            await writer.commit()

    async with models.client.start_session() as session:
        with pytest.raises(RevisionConflictError):
            await run_in_transaction(session)
    assert await RbPart.find(RbPart.note == "first").count() == 0


async def test_a_stale_linked_document_in_a_cascade_raises(models):
    part = await RbPart(note="start").insert()
    box = await RbBox(label="box", part=part).insert()
    mine = await RbBox.get(box.id, fetch_links=True)
    theirs = await RbPart.get(part.id)
    theirs.note = "theirs"
    await theirs.save()
    mine.part.note = "mine"
    writer = BulkWriter()
    await mine.save(bulk_writer=writer, link_rule=WriteRules.WRITE)
    with pytest.raises(RevisionConflictError):
        await writer.commit()
    assert (await RbPart.get(part.id)).note == "theirs"


async def test_ignore_revision_writes_over_the_other_edit(models):
    mine = await _stale_pair()
    mine.note = "mine"
    writer = BulkWriter()
    await mine.replace(bulk_writer=writer, ignore_revision=True)
    await writer.commit()
    assert (await RbPart.get(mine.id)).note == "mine"


async def test_the_repeat_loop_of_the_page(models):
    mine = await _stale_pair()
    part_id = mine.id
    for attempt in range(2):
        part = await RbPart.get(part_id)
        part.note += "+"
        writer = BulkWriter()
        await part.replace(bulk_writer=writer)
        if attempt == 0:  # someone else writes between the queue and commit
            other = await RbPart.get(part_id)
            other.note = "other"
            await other.save()
        try:
            await writer.commit()
            break
        except RevisionConflictError:
            continue
    assert (await RbPart.get(part_id)).note == "other+"

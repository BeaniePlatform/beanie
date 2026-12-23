"""BulkWriter discard lifecycle tests (decision 1107 A): discarding queued
operations via QueuedOperations.clear() or BulkWriter.__aexit__ on exception
restores each discarded document's prior Lifecycle state."""

from typing import Annotated

import pytest
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.documents import Lifecycle
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.feature


class Article(Document):
    slug: Annotated[str, Indexed(unique=True)]
    title: str


class SoftArticle(Document):
    title: str

    class Settings:
        use_soft_delete = True


async def test_clear_restores_prior_lifecycle_for_new_stored_and_marked_docs() -> (
    None
):
    async with init(Article, SoftArticle):
        new_doc = Article(slug="new-a", title="New")
        stored_doc = await Article(slug="stored-a", title="Stored").insert()
        marked_doc = await SoftArticle(title="Marked").insert()
        await marked_doc.delete()

        assert new_doc.beanie_state.lifecycle is Lifecycle.NEW
        assert stored_doc.beanie_state.lifecycle is Lifecycle.STORED
        assert marked_doc.beanie_state.lifecycle is Lifecycle.MARKED

        writer = BulkWriter()
        await Article.insert_one(new_doc, bulk_writer=writer)
        stored_doc.title = "Updated"
        await stored_doc.save(bulk_writer=writer)
        await marked_doc.restore(bulk_writer=writer)
        await Article.find(Article.slug == "stored-a").update(
            {"$set": {"title": "QueryUpdated"}}, bulk_writer=writer
        )

        assert new_doc.beanie_state.lifecycle is Lifecycle.QUEUED
        assert stored_doc.beanie_state.lifecycle is Lifecycle.QUEUED
        assert marked_doc.beanie_state.lifecycle is Lifecycle.QUEUED

        writer.operations.clear()

        assert len(writer.operations) == 0
        assert new_doc.beanie_state.lifecycle is Lifecycle.NEW
        assert stored_doc.beanie_state.lifecycle is Lifecycle.STORED
        assert marked_doc.beanie_state.lifecycle is Lifecycle.MARKED

        assert await Article.find_one(Article.slug == "new-a") is None
        fresh_stored = await Article.get(stored_doc.id)
        assert fresh_stored is not None
        assert fresh_stored.title == "Stored"
        fresh_marked = await SoftArticle.get(marked_doc.id, with_deleted=True)
        assert fresh_marked is not None
        assert fresh_marked.is_deleted() is True


async def test_aexit_exception_restores_prior_lifecycle_for_new_stored_and_marked_docs() -> (
    None
):
    async with init(Article, SoftArticle):
        new_doc = Article(slug="new-b", title="New")
        stored_doc = await Article(slug="stored-b", title="Stored").insert()
        marked_doc = await SoftArticle(title="Marked").insert()
        await marked_doc.delete()

        async def _abort_block() -> None:
            async with BulkWriter() as writer:
                await Article.insert_one(new_doc, bulk_writer=writer)
                stored_doc.title = "Updated"
                await stored_doc.save(bulk_writer=writer)
                await marked_doc.restore(bulk_writer=writer)
                assert new_doc.beanie_state.lifecycle is Lifecycle.QUEUED
                assert stored_doc.beanie_state.lifecycle is Lifecycle.QUEUED
                assert marked_doc.beanie_state.lifecycle is Lifecycle.QUEUED
                raise RuntimeError("abort writer")

        with pytest.raises(RuntimeError, match="abort writer"):
            await _abort_block()

        assert new_doc.beanie_state.lifecycle is Lifecycle.NEW
        assert stored_doc.beanie_state.lifecycle is Lifecycle.STORED
        assert marked_doc.beanie_state.lifecycle is Lifecycle.MARKED
        assert await Article.find_one(Article.slug == "new-b") is None


async def test_multiple_operations_on_same_doc_restore_original_lifecycle() -> (
    None
):
    async with init(Article):
        stored_doc = await Article(slug="multi-a", title="Initial").insert()
        assert stored_doc.beanie_state.lifecycle is Lifecycle.STORED

        writer = BulkWriter()
        stored_doc.title = "First"
        await stored_doc.save(bulk_writer=writer)
        stored_doc.title = "Second"
        await stored_doc.replace(bulk_writer=writer)
        assert stored_doc.beanie_state.lifecycle is Lifecycle.QUEUED

        writer.operations.clear()
        assert stored_doc.beanie_state.lifecycle is Lifecycle.STORED

        async def _abort_multi() -> None:
            async with BulkWriter() as ctx_writer:
                stored_doc.title = "Third"
                await stored_doc.save(bulk_writer=ctx_writer)
                stored_doc.title = "Fourth"
                await stored_doc.replace(bulk_writer=ctx_writer)
                assert stored_doc.beanie_state.lifecycle is Lifecycle.QUEUED
                raise RuntimeError("abort multi")

        with pytest.raises(RuntimeError, match="abort multi"):
            await _abort_multi()

        assert stored_doc.beanie_state.lifecycle is Lifecycle.STORED


async def test_clear_after_partial_commit_failure_restores_only_unapplied_docs() -> (
    None
):
    async with init(Article):
        await Article(slug="clash", title="Existing").insert()
        first = Article(slug="ok-1", title="First")
        second = Article(slug="clash", title="Duplicate")
        third = Article(slug="not-sent", title="Third")

        writer = BulkWriter(ordered=True)
        await Article.insert_one(first, bulk_writer=writer)
        await Article.insert_one(second, bulk_writer=writer)
        await Article.insert_one(third, bulk_writer=writer)

        with pytest.raises(BulkWriteError):
            await writer.commit()

        assert first.beanie_state.lifecycle is Lifecycle.STORED
        assert second.beanie_state.lifecycle is Lifecycle.QUEUED
        assert third.beanie_state.lifecycle is Lifecycle.QUEUED

        writer.operations.clear()

        assert first.beanie_state.lifecycle is Lifecycle.STORED
        assert second.beanie_state.lifecycle is Lifecycle.NEW
        assert third.beanie_state.lifecycle is Lifecycle.NEW

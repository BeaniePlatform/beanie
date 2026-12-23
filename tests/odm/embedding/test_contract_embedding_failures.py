"""Contract checks for embedding dimension errors and provider failures leaving DB unchanged."""

import pytest

from beanie import Document
from beanie._odm.fields import VectorIndex
from beanie.bulk import BulkWriter
from beanie.exceptions import EmbeddingDimensionError
from beanie.fields import Link, WriteRules
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.contract

EMBEDDER = RecordingEmbedder()


class Tag(Document):
    label: str = "general"


class Page(Document):
    description: str = "text"
    embedding: list[float] | None = None
    tag: Link[Tag] | None = None

    class Settings:
        use_state_management = True
        use_revision = True
        search_indexes = [
            VectorIndex(
                name="page_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


async def _nothing_written() -> bool:
    return (
        await Page.get_pymongo_collection().count_documents({}) == 0
        and await Tag.get_pymongo_collection().count_documents({}) == 0
    )


async def test_wrong_vector_length_raises_embedding_dimension_error_and_writes_nothing() -> (
    None
):
    EMBEDDER.reset()
    EMBEDDER.vector_length = 2
    async with init(Tag, Page, skip_search_indexes=True):
        page = Page(description="hello")
        with pytest.raises(
            EmbeddingDimensionError,
            match=r"vector of 2 dimensions.*declares 3",
        ) as caught:
            await page.insert()
        assert (
            caught.value.beanie_hint
            == "Make the dimensions of the VectorIndex equal to the size of the vectors of the embedder."
        )
        assert await _nothing_written()
        assert page.beanie_state.revision_id is None


async def test_wrong_vector_count_raises_embedding_dimension_error_and_writes_nothing() -> (
    None
):
    EMBEDDER.reset()
    EMBEDDER.drop_last_vector = True
    async with init(Tag, Page, skip_search_indexes=True):
        pages = [Page(description="first"), Page(description="second")]
        with pytest.raises(
            EmbeddingDimensionError, match="1 vectors for 2 texts"
        ) as caught:
            await Page.insert_many(pages)
        assert (
            caught.value.beanie_hint
            == "Check that the embedder returns one vector for each text it was given."
        )
        assert await _nothing_written()


async def test_insert_whose_embedding_fails_writes_nothing() -> None:
    EMBEDDER.reset()
    async with init(Tag, Page, skip_search_indexes=True):
        page = Page(description="new")
        EMBEDDER.broken = True
        with pytest.raises(RuntimeError, match="the embedder is down"):
            await page.insert()
        assert await _nothing_written()
        assert page.beanie_state.revision_id is None


async def test_insert_with_links_whose_embedding_fails_writes_no_link() -> (
    None
):
    EMBEDDER.reset()
    async with init(Tag, Page, skip_search_indexes=True):
        page = Page(description="new", tag=Tag(label="linked"))
        EMBEDDER.broken = True
        with pytest.raises(RuntimeError, match="the embedder is down"):
            await page.insert(link_rule=WriteRules.WRITE)
        assert await _nothing_written()
        assert page.beanie_state.revision_id is None


async def test_replace_whose_embedding_fails_keeps_stored_row_and_revision() -> (
    None
):
    EMBEDDER.reset()
    async with init(Tag, Page, skip_search_indexes=True):
        page = await Page(description="old").insert()
        old_revision = page.beanie_state.revision_id
        old_row = await Page.get_pymongo_collection().find_one(
            {"_id": page.id}
        )
        page.description = "changed text"
        EMBEDDER.broken = True
        with pytest.raises(RuntimeError, match="the embedder is down"):
            await page.replace()
        assert page.beanie_state.revision_id == old_revision
        assert (
            await Page.get_pymongo_collection().find_one({"_id": page.id})
            == old_row
        )


async def test_save_of_new_document_whose_embedding_fails_writes_nothing() -> (
    None
):
    EMBEDDER.reset()
    async with init(Tag, Page, skip_search_indexes=True):
        page = Page(description="new", tag=Tag(label="linked"))
        EMBEDDER.broken = True
        with pytest.raises(RuntimeError, match="the embedder is down"):
            await page.save(link_rule=WriteRules.WRITE)
        assert await _nothing_written()
        assert page.beanie_state.revision_id is None


async def test_save_of_stored_document_whose_embedding_fails_keeps_revision() -> (
    None
):
    EMBEDDER.reset()
    async with init(Tag, Page, skip_search_indexes=True):
        page = await Page(description="old").insert()
        old_revision = page.beanie_state.revision_id
        page.description = "changed text"
        EMBEDDER.broken = True
        with pytest.raises(RuntimeError, match="the embedder is down"):
            await page.save()
        assert page.beanie_state.revision_id == old_revision
        stored = await Page.get_pymongo_collection().find_one({"_id": page.id})
        assert stored is not None
        assert stored["description"] == "old"


async def test_queued_insert_whose_embedding_fails_queues_nothing() -> None:
    EMBEDDER.reset()
    async with init(Tag, Page, skip_search_indexes=True):
        page = Page(description="new", tag=Tag(label="linked"))
        writer = BulkWriter()
        EMBEDDER.broken = True
        with pytest.raises(RuntimeError, match="the embedder is down"):
            await Page.insert_one(
                page, bulk_writer=writer, link_rule=WriteRules.WRITE
            )
        assert len(writer.operations) == 0
        assert page.beanie_state.revision_id is None
        await writer.commit()
        assert await _nothing_written()

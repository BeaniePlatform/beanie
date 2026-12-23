"""`resolve_query_text()` must preserve the filter criteria of a vector search
so a subsequent `rank_fusion(with_deleted=True)` keeps the user's pre-filter
instead of dropping it (CORE-02-17)."""

import pytest

from beanie import Document, search
from beanie.fields import SearchIndex, VectorIndex
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()
KEYWORD = search.SearchText("shoes", path="title")


class Note(Document):
    owner: str = ""
    category: str = ""
    title: str = ""
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        use_state_management = True
        search_indexes = [
            SearchIndex(name="default", dynamic=True),
            VectorIndex(
                name="note_vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="title",
                embedder=EMBEDDER,
                on_overflow="truncate",
                filters=["_deleted_at", "owner", "category"],
            ),
        ]


@pytest.fixture
async def database():
    EMBEDDER.reset()
    async with init(Note, skip_search_indexes=True) as database:
        yield database


def _legs(query):
    stage = query.to_pipeline()[0]["$rankFusion"]
    return stage["input"]["pipelines"]


async def test_resolved_vector_search_keeps_filter_in_rank_fusion_with_deleted(
    database,
) -> None:
    leg = (
        await Note.find(Note.owner == "alice")
        .vector_search("red shoes", path="embedding", limit=5)
        .resolve_query_text()
    )
    assert len(EMBEDDER.calls) == 1

    fused = Note.rank_fusion(
        semantic=leg,
        keyword=Note.search(KEYWORD),
        limit=5,
        with_deleted=True,
    )
    pipelines = _legs(fused)

    vector_stage = pipelines["semantic"][0]["$vectorSearch"]
    assert vector_stage["filter"] == {"owner": "alice"}
    assert vector_stage["queryVector"] == [9.0, float(ord("r")), 0.0]
    assert "_deleted_at" not in str(pipelines)

    resolved_fused = await fused.resolve_query_text()
    assert len(EMBEDDER.calls) == 1
    assert _legs(resolved_fused)["semantic"][0]["$vectorSearch"]["filter"] == {
        "owner": "alice"
    }


async def test_resolved_vector_search_keeps_compound_filter_in_rank_fusion_with_deleted(
    database,
) -> None:
    leg = (
        await Note.find(Note.owner == "alice", Note.category == "work")
        .vector_search("red shoes", path="embedding", limit=5)
        .resolve_query_text()
    )

    fused = Note.rank_fusion(
        semantic=leg,
        keyword=Note.search(KEYWORD),
        limit=5,
        with_deleted=True,
    )
    pipelines = _legs(fused)

    assert pipelines["semantic"][0]["$vectorSearch"]["filter"] == {
        "$and": [{"owner": "alice"}, {"category": "work"}]
    }
    assert "_deleted_at" not in str(pipelines)


async def test_resolved_vector_search_keeps_filter_in_chained_rank_fusion_with_deleted(
    database,
) -> None:
    leg = (
        await Note.find(Note.owner == "alice")
        .vector_search("red shoes", path="embedding", limit=5)
        .resolve_query_text()
    )

    fused = Note.find_all(with_deleted=True).rank_fusion(
        {"semantic": leg, "keyword": Note.search(KEYWORD)},
        limit=5,
    )
    pipelines = _legs(fused)

    assert pipelines["semantic"][0]["$vectorSearch"]["filter"] == {
        "owner": "alice"
    }
    assert "_deleted_at" not in str(pipelines)

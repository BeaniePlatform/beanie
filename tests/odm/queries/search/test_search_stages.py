"""The `$search`, `$vectorSearch` and `$rankFusion` stages of a find query
(docs/odm/atlas-search.md, vector-search.md, hybrid-search.md): their place in
the pipeline, the score fields of a projection model, a copy of the stage, a
vector text that is not embedded yet."""

from typing import Annotated, Any

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import (
    RankFusionDetails,
    RankFusionScore,
    SearchScore,
    VectorIndex,
    VectorSearchScore,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

TEXT = {"text": {"query": "cat", "path": "name"}}
VECTOR = [0.1, 0.2, 0.3]


class PipeItem(Document):
    name: str = ""
    price: int = 0
    vec: list[float] = []

    class Settings:
        search_indexes = [
            VectorIndex(
                name="vec_index",
                path="vec",
                dimensions=3,
                similarity="cosine",
                filters=["price"],
            )
        ]


class ScoredItem(PipeItem):
    score: float = SearchScore()


class RelevanceItem(PipeItem):
    relevance: Annotated[float, Field(alias="rel")] = SearchScore()


class VectorScoredItem(PipeItem):
    score: float = VectorSearchScore()


class FusedItem(PipeItem):
    fused: float = RankFusionScore()


class DetailedItem(PipeItem):
    fused: float = RankFusionScore()
    details: dict[str, Any] | None = RankFusionDetails()


class Embedder:
    """An embedder that must never be asked: the text is not embedded."""

    async def embed_documents(self, documents, *, settings=None):
        raise AssertionError

    async def embed_query(self, query, *, settings=None):
        raise AssertionError


class Embedded(Document):
    name: str = ""
    vec: list[float] = []

    class Settings:
        use_state_management = True
        search_indexes = [
            VectorIndex(
                name="vec_index",
                path="vec",
                dimensions=3,
                similarity="cosine",
                embedder=Embedder(),
                source="name",
                max_chars=0,
            )
        ]


@pytest.fixture
async def database():
    async with init(PipeItem, Embedded, skip_search_indexes=True) as database:
        yield database


def stages_of(query, *extra):
    return query.build_aggregation_pipeline(*extra)


def kinds(stages):
    return [next(iter(stage)) for stage in stages]


def hybrid():
    first = PipeItem.find().vector_search(VECTOR, path="vec", limit=3)
    second = PipeItem.find().search(TEXT, index="default")
    return {"first": first, "second": second}


def test_search_stage_is_first_and_filter_follows(database):
    query = PipeItem.find(PipeItem.price > 1).search(TEXT, index="default")
    stages = stages_of(query)
    assert list(stages[0]) == ["$search"]
    assert stages[1] == {"$match": {"price": {"$gt": 1}}}


def test_search_score_field_adds_one_stage(database):
    query = PipeItem.find().project(ScoredItem).search(TEXT, index="default")
    stages = stages_of(query)
    assert list(stages[0]) == ["$search"]
    assert kinds(stages)[1] in ("$addFields", "$set")
    added = next(iter(stages[1].values()))
    assert added == {"score": {"$meta": "searchScore"}}


def test_a_score_field_with_an_alias_is_added_under_the_alias(database):
    query = (
        PipeItem.find().project(RelevanceItem).search(TEXT, index="default")
    )
    added = next(iter(stages_of(query)[1].values()))
    assert added == {"rel": {"$meta": "searchScore"}}


def test_no_score_field_adds_no_stage(database):
    query = PipeItem.find().search(TEXT, index="default")
    assert kinds(stages_of(query)) == ["$search"]


def test_vector_search_with_a_vector(database):
    query = PipeItem.find().vector_search(VECTOR, path="vec", limit=3)
    stages = stages_of(query)
    assert list(stages[0]) == ["$vectorSearch"]
    assert stages[0]["$vectorSearch"]["queryVector"] == VECTOR


def test_vector_score_field(database):
    query = (
        PipeItem.find()
        .project(VectorScoredItem)
        .vector_search(VECTOR, path="vec", limit=3)
    )
    stages = stages_of(query)
    added = next(iter(stages[1].values()))
    assert added == {"score": {"$meta": "vectorSearchScore"}}


def test_returned_search_stage_is_a_copy(database):
    query = PipeItem.find().vector_search(VECTOR, path="vec", limit=3)
    stages = stages_of(query)
    stages[0]["$vectorSearch"]["limit"] = 99
    assert stages_of(query)[0]["$vectorSearch"]["limit"] == 3


def test_vector_text_not_yet_embedded_is_refused(database):
    query = Embedded.find().vector_search("some text", path="vec", limit=3)
    with pytest.raises(QueryError):
        stages_of(query)


def test_rank_fusion_stage(database):
    fused = PipeItem.find().rank_fusion(
        hybrid(), limit=4, weights={"first": 2.0, "second": 1.0}
    )
    stages = stages_of(fused)
    assert list(stages[0]) == ["$rankFusion"]
    body = stages[0]["$rankFusion"]
    assert body["combination"] == {"weights": {"first": 2.0, "second": 1.0}}
    assert "scoreDetails" not in body
    assert stages[-1] == {"$limit": 4}


def test_rank_fusion_score_and_details_fields(database):
    fused = (
        PipeItem.find().project(DetailedItem).rank_fusion(hybrid(), limit=4)
    )
    stages = stages_of(fused)
    assert stages[0]["$rankFusion"]["scoreDetails"] is True
    added = next(iter(stages[1].values()))
    assert added == {
        "fused": {"$meta": "score"},
        "details": {"$meta": "scoreDetails"},
    }


def test_rank_fusion_score_only_has_no_details(database):
    fused = PipeItem.find().project(FusedItem).rank_fusion(hybrid(), limit=4)
    stages = stages_of(fused)
    assert "scoreDetails" not in stages[0]["$rankFusion"]
    assert next(iter(stages[1].values())) == {"fused": {"$meta": "score"}}

"""Vector, VectorIndex, VectorFilter, VectorSearchScore, and Embedded option propagation."""

from typing import Annotated

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.embedding import source_fingerprint
from beanie._odm.fields import (
    AutoEmbedIndex,
    Embedded,
    Vector,
    VectorFilter,
    VectorIndex,
    VectorSearchScore,
)
from beanie._odm.fields.vector import VECTOR_SEARCH_SCORE
from beanie.exceptions import ModelError
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.unit

EMBEDDER = RecordingEmbedder()

NOT_INDEX_OPTIONS = {
    Vector: {"name"},
    Embedded: {"name", "vector_field", "hash_field"},
}


def _truncate_three(text: str) -> str:
    return text[:3]


def _vector_indexes(model: type[Document]) -> dict[str, VectorIndex]:
    return {
        index.name: index
        for index in model.beanie_model.settings.search_indexes
        if isinstance(index, VectorIndex)
    }


class PlainAnnotated(Document):
    title: str
    embedding: Annotated[
        list[float], Vector(dimensions=3, similarity="cosine")
    ]


class OptionalAnnotated(Document):
    embedding: Annotated[
        list[float] | None,
        Vector(dimensions=3, similarity="euclidean", name="my_vec"),
    ] = None


class FilteredCatalog(Document):
    category: Annotated[str, VectorFilter()]
    price: Annotated[float, VectorFilter()] = 0.0
    note: str = ""
    embedding: Annotated[
        list[float], Vector(dimensions=3, similarity="cosine")
    ]


class DualVectorItem(Document):
    kind: Annotated[str, VectorFilter()]
    only_primary: Annotated[str, VectorFilter(index="primary_vec")] = ""
    primary: Annotated[
        list[float],
        Vector(dimensions=3, similarity="cosine", name="primary_vec"),
    ]
    secondary: Annotated[
        list[float],
        Vector(dimensions=3, similarity="cosine", name="secondary_vec"),
    ]


class ExplicitIndexItem(Document):
    category: Annotated[str, VectorFilter()]
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="explicit",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["other"],
            )
        ]


class AutoEmbedItem(Document):
    category: Annotated[str, VectorFilter()]
    description: str = ""

    class Settings:
        search_indexes = [
            AutoEmbedIndex(name="auto", path="description", model="voyage-4")
        ]


class IdenticalBothItem(Document):
    embedding: Annotated[
        list[float], Vector(dimensions=3, similarity="cosine")
    ]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="embedding_vector",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class ConflictingBothItem(Document):
    embedding: Annotated[
        list[float], Vector(dimensions=3, similarity="cosine")
    ]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="embedding_vector",
                path="embedding",
                dimensions=5,
                similarity="cosine",
            )
        ]


class UnknownFilterTarget(Document):
    category: Annotated[str, VectorFilter(index="missing_index")]
    embedding: Annotated[
        list[float], Vector(dimensions=3, similarity="cosine")
    ]


class VectorOnString(Document):
    title: Annotated[str, Vector(dimensions=3, similarity="cosine")]


class EmbeddedArticle(Document):
    description: str | None = None
    embedding: Annotated[
        list[float] | None,
        Vector(
            dimensions=3,
            similarity="cosine",
            source="description",
            embedder=EMBEDDER,
            on_overflow="truncate",
            fingerprint="embedding_hash",
        ),
    ] = None
    embedding_hash: str | None = None


class ScoredResultProjection(BaseModel):
    title: str
    score: float = VectorSearchScore()
    custom_score: float = VectorSearchScore(default=-1.0)


async def test_vector_annotation_becomes_a_vector_index() -> None:
    async with init(
        PlainAnnotated, OptionalAnnotated, skip_search_indexes=True
    ):
        assert _vector_indexes(PlainAnnotated) == {
            "embedding_vector": VectorIndex(
                name="embedding_vector",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        }
        assert list(_vector_indexes(OptionalAnnotated)) == ["my_vec"]


async def test_vector_filter_fields_become_filters_in_field_order() -> None:
    async with init(FilteredCatalog, skip_search_indexes=True):
        index = _vector_indexes(FilteredCatalog)["embedding_vector"]
        assert index.filters == ["category", "price"]
        assert index.build_definition()["fields"][1:] == [
            {"type": "filter", "path": "category"},
            {"type": "filter", "path": "price"},
        ]


async def test_vector_filter_works_in_vector_search_pipeline() -> None:
    async with init(FilteredCatalog, skip_search_indexes=True):
        query = FilteredCatalog.find(
            FilteredCatalog.category == "pets"
        ).vector_search([0.1, 0.2, 0.3], path="embedding", limit=3)

        assert query.build_aggregation_pipeline()[0]["$vectorSearch"][
            "filter"
        ] == {"category": "pets"}


async def test_vector_filter_applies_to_all_or_named_index() -> None:
    async with init(DualVectorItem, skip_search_indexes=True):
        indexes = _vector_indexes(DualVectorItem)
        assert indexes["primary_vec"].filters == ["kind", "only_primary"]
        assert indexes["secondary_vec"].filters == ["kind"]


async def test_vector_filter_merges_into_explicit_settings_index_without_mutating_it() -> (
    None
):
    async with init(ExplicitIndexItem, skip_search_indexes=True):
        index = _vector_indexes(ExplicitIndexItem)["explicit"]
        assert index.filters == ["other", "category"]
        declared = ExplicitIndexItem.Settings.search_indexes[0]
        assert isinstance(declared, VectorIndex)
        assert declared.filters == ["other"]


async def test_vector_filter_merges_into_auto_embed_index() -> None:
    async with init(AutoEmbedItem, skip_search_indexes=True):
        (index,) = AutoEmbedItem.beanie_model.settings.search_indexes
        assert isinstance(index, AutoEmbedIndex)
        assert index.filters == ["category"]


async def test_identical_index_in_annotation_and_settings_deduplicates() -> (
    None
):
    async with init(IdenticalBothItem, skip_search_indexes=True):
        assert len(IdenticalBothItem.beanie_model.settings.search_indexes) == 1


async def test_conflicting_index_under_same_name_is_refused() -> None:
    with pytest.raises(ModelError, match="embedding_vector") as caught:
        async with init(ConflictingBothItem, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Declare the index in one place only, or make both definitions equal."
    )


async def test_vector_filter_for_unknown_index_is_refused() -> None:
    with pytest.raises(ModelError, match="missing_index") as caught:
        async with init(UnknownFilterTarget, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Use the name of a vector index declared on the model, or remove the index= argument."
    )


async def test_vector_annotation_requires_list_of_floats() -> None:
    with pytest.raises(ModelError, match="title") as caught:
        async with init(VectorOnString, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Put Vector() on a field whose type is list[float]."
    )


async def test_source_embedder_and_fingerprint_work_through_vector_annotation() -> (
    None
):
    EMBEDDER.reset()
    async with init(EmbeddedArticle, skip_search_indexes=True):
        doc = await EmbeddedArticle(description="hello").insert()

        assert doc.embedding == [5.0, float(ord("h")), 0.0]
        assert doc.embedding_hash == source_fingerprint("hello", "truncate")


def test_vector_search_score_sets_default_and_metadata_marker() -> None:
    row = ScoredResultProjection(title="item")
    assert row.score == 0.0
    assert row.custom_score == -1.0
    extra = ScoredResultProjection.model_fields["score"].json_schema_extra
    assert isinstance(extra, dict)
    assert extra.get(VECTOR_SEARCH_SCORE) is True


@pytest.mark.parametrize("annotation", [Vector, Embedded])
def test_every_shared_annotation_field_reaches_vector_index(
    annotation: type[Vector] | type[Embedded],
) -> None:
    names = set(annotation.model_fields)
    index_fields = set(VectorIndex.model_fields)
    for name in names - NOT_INDEX_OPTIONS[annotation]:
        assert name in index_fields or name == "embedder", name


def test_vector_copies_every_option_to_vector_index() -> None:
    marker = Vector(
        dimensions=3,
        similarity="cosine",
        filters=["category"],
        source="text",
        embedder=EMBEDDER,
        on_overflow="truncate",
        max_chars=7,
        truncator=_truncate_three,
        fingerprint="hash",
    )
    index = marker.build_index("embedding")
    assert index.name == "embedding_vector"
    assert index.path == "embedding"
    assert index.filters == ["category"]
    assert index.source == "text"
    assert index.embedder is EMBEDDER
    assert index.on_overflow == "truncate"
    assert index.max_chars == 7
    assert index.truncator is _truncate_three
    assert index.fingerprint == "hash"


def test_embedded_copies_every_option_to_vector_index() -> None:
    marker = Embedded(
        embedder=EMBEDDER,
        dimensions=3,
        similarity="dotProduct",
        filters=["category"],
        on_overflow="error",
        max_chars=9,
        truncator=_truncate_three,
    )
    index = marker.build_index("text")
    assert index.name == "text_embedded"
    assert index.path == "text_embedding"
    assert index.source == "text"
    assert index.fingerprint == "text_embedding_hash"
    assert index.embedder is EMBEDDER
    assert index.filters == ["category"]
    assert index.on_overflow == "error"
    assert index.max_chars == 9
    assert index.truncator is _truncate_three

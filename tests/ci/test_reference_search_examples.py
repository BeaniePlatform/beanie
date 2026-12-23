"""The examples of contracts/reference/search.md that need no server (#944)."""

from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import ValidationError

from beanie import search
from beanie.exceptions import QueryError, SearchDefinitionError
from beanie.fields import (
    AutoEmbedIndex,
    Embedded,
    RankFusionDetails,
    RankFusionScore,
    SearchIndex,
    SearchScore,
    Vector,
    VectorFilter,
    VectorIndex,
    VectorSearchScore,
)


class _Result:
    embeddings: Sequence[Sequence[float]] = ()


class _Embedder:
    async def embed_documents(
        self, documents: Sequence[str], *, settings: Any = None
    ) -> _Result:
        return _Result()

    async def embed_query(
        self, query: str, *, settings: Any = None
    ) -> _Result:
        return _Result()


def _index(**options):
    return VectorIndex(
        name="v", path="e", dimensions=3, similarity="cosine", **options
    )


def test_text_phrase_autocomplete_compile():
    assert search.SearchText("cat", path="title").compile() == {
        "text": {"query": "cat", "path": "title"}
    }
    assert search.SearchText(
        "cat", path=["a", "b"], fuzzy={"maxEdits": 1}
    ).compile() == {
        "text": {
            "query": "cat",
            "path": ["a", "b"],
            "fuzzy": {"maxEdits": 1},
        }
    }
    assert search.Phrase("big cat", path="t", slop=2).compile() == {
        "phrase": {"query": "big cat", "path": "t", "slop": 2}
    }
    assert search.Autocomplete("ca", path="t").compile() == {
        "autocomplete": {"query": "ca", "path": "t"}
    }


def test_compound_compiles():
    compiled = search.Compound(
        must=[search.SearchText("c", path="t")],
        filters=[{"equals": {"path": "x", "value": 1}}],
        must_not=[search.Phrase("d", path="t")],
        minimum_should_match=1,
    ).compile()
    assert compiled == {
        "compound": {
            "must": [{"text": {"query": "c", "path": "t"}}],
            "filter": [{"equals": {"path": "x", "value": 1}}],
            "mustNot": [{"phrase": {"query": "d", "path": "t"}}],
            "minimumShouldMatch": 1,
        }
    }
    with pytest.raises(QueryError, match="at least one clause"):
        search.Compound()


def test_search_index_needs_a_mapping():
    index = SearchIndex(name="d", fields={"title": {"type": "string"}})
    assert index.build_definition() == {
        "mappings": {"dynamic": False, "fields": {"title": {"type": "string"}}}
    }
    with pytest.raises(SearchDefinitionError, match="needs dynamic=True"):
        SearchIndex()


def test_search_index_matches_the_server():
    index = SearchIndex(fields={"title": {"type": "string"}})
    extra_key = {
        "mappings": {
            "dynamic": False,
            "fields": {"title": {"type": "string", "store": True}},
        }
    }
    extra_field = {
        "mappings": {
            "dynamic": False,
            "fields": {
                "title": {"type": "string"},
                "x": {"type": "string"},
            },
        }
    }
    assert index.matches(extra_key) is True
    assert index.matches(extra_field) is False


def test_score_markers():
    assert SearchScore().json_schema_extra == {"search_score": True}
    assert SearchScore(1.5).default == pytest.approx(1.5)
    assert VectorSearchScore().json_schema_extra == {
        "vector_search_score": True
    }
    assert RankFusionScore().json_schema_extra == {"rank_fusion_score": True}
    assert RankFusionDetails().json_schema_extra == {
        "rank_fusion_details": True
    }


def test_vector_index_definition():
    index = _index(filters=["cat"])
    assert index.build_definition() == {
        "fields": [
            {
                "type": "vector",
                "path": "e",
                "numDimensions": 3,
                "similarity": "cosine",
            },
            {"type": "filter", "path": "cat"},
        ]
    }
    assert index.matches(index.build_definition()) is True


def test_vector_index_needs_source_and_embedder_together():
    with pytest.raises(ValidationError, match="both source and embedder"):
        _index(source="t")
    with pytest.raises(ValidationError, match="fingerprint needs a source"):
        _index(fingerprint="h")
    with pytest.raises(ValidationError, match="longer than the model"):
        _index(source="t", embedder=_Embedder())


def test_prepare_text_and_provider_settings():
    index = _index(
        source="t", embedder=_Embedder(), max_chars=5, truncator=str.strip
    )
    assert index.prepare_text("  abcdefghij ") == "abcde"
    assert index.provider_settings() is None
    truncating = _index(
        source="t", embedder=_Embedder(), on_overflow="truncate"
    )
    assert truncating.provider_settings() == {"truncate": True}


def test_vector_and_embedded_build_indexes():
    built = Vector(dimensions=4, similarity="dotProduct").build_index(
        "embedding"
    )
    assert (built.name, built.path) == ("embedding_vector", "embedding")
    embedded = Embedded(
        embedder=_Embedder(), dimensions=4, similarity="cosine", max_chars=0
    )
    assert embedded.vector_name("description") == "description_embedding"
    assert embedded.hash_name("description") == "description_embedding_hash"
    index = embedded.build_index("description")
    assert index.name == "description_embedded"
    assert index.source == "description"
    assert index.fingerprint == "description_embedding_hash"
    assert VectorFilter(index="v").index == "v"


def test_auto_embed_index_definition():
    index = AutoEmbedIndex(
        name="auto", path="description", model="voyage-4", filters=["c"]
    )
    assert index.build_definition() == {
        "fields": [
            {
                "type": "autoEmbed",
                "modality": "text",
                "path": "description",
                "model": "voyage-4",
            },
            {"type": "filter", "path": "c"},
        ]
    }
    assert index.matches(index.build_definition()) is True


def test_the_search_definition_error_is_inside_the_validation_error():
    # a call of the class raises the Beanie error itself; a model built from
    # a dict is validated by pydantic, which keeps the error inside its own
    with pytest.raises(ValidationError) as caught:
        SearchIndex.model_validate({})
    context = caught.value.errors()[0].get("ctx")
    assert context is not None
    inner = context["error"]
    assert isinstance(inner, SearchDefinitionError)
    assert isinstance(inner, ValueError)

"""Embedded(...) annotation generates sibling vector and fingerprint fields."""

from typing import Annotated

import pytest

from beanie import Document
from beanie._odm.embedding import source_fingerprint
from beanie._odm.fields import Embedded, VectorFilter, VectorIndex
from beanie.exceptions import EmbeddingDimensionError, ModelError
from tests.support.database import init, init_on, scratch_database
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


def _index(model: type[Document], name: str) -> VectorIndex:
    for index in model.beanie_model.settings.search_indexes:
        if isinstance(index, VectorIndex) and index.name == name:
            return index
    raise AssertionError(f"no index {name}")


class Article(Document):
    title: str
    category: Annotated[str, VectorFilter()] = "misc"
    description: Annotated[
        str | None,
        Embedded(
            embedder=EMBEDDER,
            dimensions=3,
            similarity="cosine",
            on_overflow="truncate",
        ),
    ] = None


class RenamedArticle(Document):
    body: Annotated[
        str | None,
        Embedded(
            embedder=EMBEDDER,
            dimensions=3,
            similarity="euclidean",
            name="body_idx",
            vector_field="body_vec",
            hash_field="body_vec_hash",
            on_overflow="error",
        ),
    ] = None


class BilingualArticle(Document):
    headline: Annotated[
        str | None,
        Embedded(
            embedder=EMBEDDER,
            dimensions=3,
            similarity="cosine",
            on_overflow="truncate",
        ),
    ] = None
    summary: Annotated[
        str | None,
        Embedded(
            embedder=EMBEDDER,
            dimensions=3,
            similarity="cosine",
            on_overflow="truncate",
        ),
    ] = None


class MismatchedDimensionArticle(Document):
    text: Annotated[
        str | None,
        Embedded(
            embedder=EMBEDDER,
            dimensions=5,
            similarity="cosine",
            on_overflow="truncate",
        ),
    ] = None


class ClashingFieldArticle(Document):
    description: Annotated[
        str | None,
        Embedded(
            embedder=EMBEDDER,
            dimensions=3,
            similarity="cosine",
            on_overflow="truncate",
        ),
    ] = None
    description_embedding: list[float] | None = None


class NonTextEmbeddedItem(Document):
    amount: Annotated[
        int,
        Embedded(
            embedder=EMBEDDER,
            dimensions=3,
            similarity="cosine",
            on_overflow="truncate",
        ),
    ] = 0


class FeaturedArticle(Article):
    highlight: str = ""


async def test_embedded_adds_hidden_sibling_vector_and_hash_fields() -> None:
    async with init(Article, skip_search_indexes=True):
        fields = Article.model_fields
        assert "description_embedding" in fields
        assert "description_embedding_hash" in fields
        article = Article(title="news", description="hello")
        assert article.model_dump()["description_embedding"] is None
        assert "description_embedding=" not in repr(article)


async def test_embedded_builds_equivalent_vector_index() -> None:
    async with init(Article, skip_search_indexes=True):
        assert _index(Article, "description_embedded") == VectorIndex(
            name="description_embedded",
            path="description_embedding",
            dimensions=3,
            similarity="cosine",
            filters=["category"],
            source="description",
            embedder=EMBEDDER,
            on_overflow="truncate",
            fingerprint="description_embedding_hash",
        )


async def test_insert_and_save_embed_and_store_sibling_fields() -> None:
    EMBEDDER.reset()
    async with init(Article, skip_search_indexes=True):
        article = await Article(title="news", description="hello").insert()

        raw = await Article.get_pymongo_collection().find_one(
            {"_id": article.id}
        )
        assert raw is not None
        assert raw["description"] == "hello"
        assert raw["description_embedding"] == [5.0, float(ord("h")), 0.0]
        assert raw["description_embedding_hash"] == source_fingerprint(
            "hello", "truncate"
        )

        loaded = await Article.get(article.id)
        assert loaded is not None
        loaded.description = "hello world"
        await loaded.save()

        raw = await Article.get_pymongo_collection().find_one(
            {"_id": article.id}
        )
        assert raw is not None
        assert raw["description_embedding"] == [11.0, float(ord("h")), 0.0]


async def test_queries_on_text_and_generated_vector_field_work() -> None:
    async with init(Article, skip_search_indexes=True):
        assert Article.find(Article.description == "x").get_filter_query() == {
            "description": "x"
        }
        path = vars(Article)["description_embedding"]
        query = Article.find(Article.category == "pets").vector_search(
            [0.1, 0.2, 0.3], path=path, limit=3
        )
        stage = query.build_aggregation_pipeline()[0]["$vectorSearch"]
        assert stage["path"] == "description_embedding"
        assert stage["filter"] == {"category": "pets"}


async def test_embedded_names_and_options_can_be_overridden() -> None:
    async with init(RenamedArticle, skip_search_indexes=True):
        index = _index(RenamedArticle, "body_idx")
        assert index.path == "body_vec"
        assert index.fingerprint == "body_vec_hash"
        assert index.on_overflow == "error"
        assert index.similarity == "euclidean"
        assert {"body_vec", "body_vec_hash"} <= set(
            RenamedArticle.model_fields
        )


async def test_two_embedded_fields_create_two_indexes_and_four_siblings() -> (
    None
):
    EMBEDDER.reset()
    async with init(BilingualArticle, skip_search_indexes=True):
        assert (
            _index(BilingualArticle, "headline_embedded").path
            == "headline_embedding"
        )
        assert (
            _index(BilingualArticle, "summary_embedded").path
            == "summary_embedding"
        )
        doc = await BilingualArticle(headline="aa", summary="bbb").insert()
        stored = doc.model_dump()
        assert stored["headline_embedding"] == [2.0, float(ord("a")), 0.0]
        assert stored["summary_embedding"] == [3.0, float(ord("b")), 0.0]


async def test_wrong_dimension_on_embedded_raises_embedding_dimension_error() -> (
    None
):
    EMBEDDER.reset()
    async with init(MismatchedDimensionArticle, skip_search_indexes=True):
        with pytest.raises(
            EmbeddingDimensionError,
            match=r"vector of 3 dimensions.*declares 5",
        ) as caught:
            await MismatchedDimensionArticle(text="hello").insert()
        assert (
            caught.value.beanie_hint
            == "Make the dimensions of the VectorIndex equal to the size of the vectors of the embedder."
        )


async def test_existing_field_clashing_with_generated_name_is_refused() -> (
    None
):
    with pytest.raises(ModelError, match="description_embedding") as caught:
        async with init(ClashingFieldArticle, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Rename the field of the model, or set vector_field= / hash_field= on Embedded()."
    )


async def test_embedded_on_non_string_field_is_refused() -> None:
    with pytest.raises(ModelError, match="amount") as caught:
        async with init(NonTextEmbeddedItem, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Put Embedded() on a field whose type is str."
    )


async def test_reinitializing_and_subclassing_embedded_model_succeeds() -> (
    None
):
    async with scratch_database("embedded_sub") as database:
        await init_on(database, Article, skip_search_indexes=True)
        await init_on(
            database, Article, FeaturedArticle, skip_search_indexes=True
        )

        assert "description_embedding" in FeaturedArticle.model_fields
        assert (
            _index(FeaturedArticle, "description_embedded").source
            == "description"
        )

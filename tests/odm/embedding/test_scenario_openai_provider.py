"""Opt-in scenario smoke test against the real OpenAI embeddings API.

Skipped unless OPENAI_API_KEY is set in the environment and
`pydantic-ai-slim[openai]` is installed.
"""

import os
from typing import Any

import pytest

from beanie import Document
from beanie.fields import VectorIndex
from tests.support.database import init, require_atlas_search
from tests.support.search import eventually

MODEL = "openai:text-embedding-3-small"
DIMENSIONS = 1536

pytestmark = [pytest.mark.scenario, pytest.mark.slow]


@pytest.fixture(scope="module")
def embedder() -> Any:
    if not os.environ.get("OPENAI_API_KEY"):
        pytest.skip(
            "set OPENAI_API_KEY in the environment to run OpenAI tests"
        )
    pydantic_ai = pytest.importorskip("pydantic_ai")
    pytest.importorskip("openai")
    return pydantic_ai.Embedder(MODEL)


def _product_model(embedder: Any, **overflow: Any) -> type[Document]:
    class OpenAIProduct(Document):
        description: str | None = None
        embedding: list[float] | None = None
        embedding_hash: str | None = None

        class Settings:
            search_indexes = [
                VectorIndex(
                    name="openai_index",
                    path="embedding",
                    dimensions=DIMENSIONS,
                    similarity="cosine",
                    source="description",
                    embedder=embedder,
                    **{"max_chars": 20000, **overflow},
                    fingerprint="embedding_hash",
                )
            ]

    return OpenAIProduct


async def test_insert_and_save_embed_with_openai_provider(
    embedder: Any,
) -> None:
    product_class = _product_model(embedder)
    async with init(product_class, skip_search_indexes=True):
        product = await product_class(description="red running shoes").insert()
        assert product.embedding is not None
        assert len(product.embedding) == DIMENSIONS
        assert product.embedding_hash is not None
        assert len(product.embedding_hash) == 16
        first_vector = list(product.embedding)
        first_hash = product.embedding_hash

        product.description = "a recipe for tomato soup"
        await product.save()

        stored = await product_class.get(product.id)
        assert stored is not None
        assert stored.embedding is not None
        assert stored.embedding != first_vector
        assert stored.embedding_hash is not None
        assert stored.embedding_hash != first_hash


async def test_insert_many_embeds_in_one_call_and_reembed_works(
    embedder: Any,
) -> None:
    product_class = _product_model(embedder)
    async with init(product_class, skip_search_indexes=True):
        await product_class.insert_many(
            [
                product_class(description="red running shoes"),
                product_class(description="a recipe for tomato soup"),
            ]
        )
        stored = await product_class.find_all().to_list()
        assert len(stored) == 2
        assert all(
            row.embedding is not None and len(row.embedding) == DIMENSIONS
            for row in stored
        )

        assert await product_class.reembed(batch_size=1) == 2


async def test_a_long_text_under_the_limit_is_embedded(embedder: Any) -> None:
    product_class = _product_model(embedder)
    async with init(product_class, skip_search_indexes=True):
        product = await product_class(
            description="running shoes " * 1000
        ).insert()

        assert product.embedding is not None
        assert len(product.embedding) == DIMENSIONS


async def test_max_chars_keeps_a_very_long_text_within_the_limit(
    embedder: Any,
) -> None:
    product_class = _product_model(embedder)
    async with init(product_class, skip_search_indexes=True):
        product = await product_class(
            description="running shoes " * 6000
        ).insert()

        assert product.embedding is not None
        assert len(product.embedding) == DIMENSIONS


async def test_without_a_limit_openai_rejects_a_text_over_8192_tokens(
    embedder: Any,
) -> None:
    exceptions = pytest.importorskip("pydantic_ai.exceptions")
    product_class = _product_model(embedder, max_chars=0)
    async with init(product_class, skip_search_indexes=True):
        with pytest.raises(exceptions.ModelHTTPError):
            await product_class(description="running shoes " * 6000).insert()


@pytest.mark.atlas
async def test_a_text_query_ranks_by_meaning(embedder: Any) -> None:
    await require_atlas_search()
    product_class = _product_model(embedder)
    async with init(product_class, wait_for_search_indexes=True):
        await product_class.insert_many(
            [
                product_class(description="red running shoes for the road"),
                product_class(description="lightweight trail sneakers"),
                product_class(description="a recipe for tomato soup"),
            ]
        )

        results = await eventually(
            lambda: product_class.vector_search(
                "footwear for jogging", path="embedding", limit=2
            ).to_list(),
            lambda rows: len(rows) == 2,
            "the vector index did not see the documents",
        )

        found = [row.description for row in results]
        assert "a recipe for tomato soup" not in found
        assert len(found) == 2

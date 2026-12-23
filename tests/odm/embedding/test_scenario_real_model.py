"""Opt-in scenario smoke test with a real local sentence-transformers model.

Skipped unless BEANIE_REAL_EMBEDDINGS=1 and
`pydantic-ai-slim[sentence-transformers]` is installed.
"""

import os
from typing import Any

import pytest

from beanie import Document
from beanie.fields import VectorIndex
from tests.support.database import init, require_atlas_search
from tests.support.search import eventually

MODEL = "sentence-transformers:sentence-transformers/all-MiniLM-L6-v2"
DIMENSIONS = 384

pytestmark = [
    pytest.mark.scenario,
    pytest.mark.slow,
    pytest.mark.skipif(
        os.environ.get("BEANIE_REAL_EMBEDDINGS") != "1",
        reason="set BEANIE_REAL_EMBEDDINGS=1 to run with a real embedding model",
    ),
]


@pytest.fixture(scope="module")
def embedder() -> Any:
    pytest.importorskip("sentence_transformers")
    pydantic_ai = pytest.importorskip("pydantic_ai")
    return pydantic_ai.Embedder(MODEL)


def _product_model(embedder: Any) -> type[Document]:
    class RealModelProduct(Document):
        description: str | None = None
        embedding: list[float] | None = None

        class Settings:
            use_state_management = True
            search_indexes = [
                VectorIndex(
                    name="real_model_index",
                    path="embedding",
                    dimensions=DIMENSIONS,
                    similarity="cosine",
                    source="description",
                    embedder=embedder,
                    on_overflow="truncate",
                )
            ]

    return RealModelProduct


async def test_a_real_model_embeds_on_write_and_changes_on_save(
    embedder: Any,
) -> None:
    product_class = _product_model(embedder)
    async with init(product_class, skip_search_indexes=True):
        product = await product_class(description="red running shoes").insert()
        assert product.embedding is not None
        assert len(product.embedding) == DIMENSIONS
        first = list(product.embedding)

        product.description = "a recipe for tomato soup"
        await product.save()
        assert product.embedding is not None
        assert product.embedding != first

        stored = await product_class.get(product.id)
        assert stored is not None
        assert stored.embedding == product.embedding


async def test_the_embedder_accepts_the_truncate_setting_beanie_sends(
    embedder: Any,
) -> None:
    product_class = _product_model(embedder)
    async with init(product_class, skip_search_indexes=True):
        very_long = "running shoes " * 2000
        product = await product_class(description=very_long).insert()

        assert product.embedding is not None
        assert len(product.embedding) == DIMENSIONS


async def test_reembed_works_with_a_real_model(embedder: Any) -> None:
    product_class = _product_model(embedder)
    async with init(product_class, skip_search_indexes=True):
        await product_class.insert_many(
            [
                product_class(description="red running shoes"),
                product_class(description="a recipe for tomato soup"),
            ]
        )

        count = await product_class.reembed(batch_size=1)

        assert count == 2


@pytest.mark.atlas
async def test_text_search_ranks_by_meaning(embedder: Any) -> None:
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
            lambda: (
                product_class.find_all(ignore_cache=True)
                .vector_search(
                    "running footwear", path=product_class.embedding, limit=2
                )
                .to_list()
            ),
            lambda rows: len(rows) == 2,
            "the vector index did not see the documents",
        )

        found = [row.description for row in results]
        assert "a recipe for tomato soup" not in found
        assert len(found) == 2

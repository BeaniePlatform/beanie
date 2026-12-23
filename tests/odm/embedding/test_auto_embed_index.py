"""AutoEmbedIndex definition, text query pipeline building, and real Atlas cluster e2e."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import TypeVar

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from beanie import Document
from beanie._odm.fields import AutoEmbedIndex, VectorIndex, VectorSearchScore
from beanie.exceptions import QueryError, VectorFilterNotAllowedError
from tests.support.database import init, init_on, unique_database_name

pytestmark = pytest.mark.feature

T = TypeVar("T")


def test_auto_embed_index_definition() -> None:
    index = AutoEmbedIndex(
        name="auto", path="description", model="voyage-4", filters=["category"]
    )

    assert index.build_definition() == {
        "fields": [
            {
                "type": "autoEmbed",
                "modality": "text",
                "path": "description",
                "model": "voyage-4",
            },
            {"type": "filter", "path": "category"},
        ]
    }
    assert index.index_type == "vectorSearch"


def test_auto_embed_index_matches_server_definition_exactly() -> None:
    index = AutoEmbedIndex(name="auto", path="description", model="voyage-4")

    assert index.matches(index.build_definition())
    assert not index.matches(
        AutoEmbedIndex(
            name="auto", path="description", model="voyage-4-lite"
        ).build_definition()
    )


class CatalogItem(Document):
    description: str
    category: str = "misc"
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            AutoEmbedIndex(
                name="auto_index",
                path="description",
                model="voyage-4",
                filters=["category"],
            ),
            VectorIndex(
                name="vector_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            ),
        ]


class CatalogItemProjection(CatalogItem):
    score: float = VectorSearchScore()


@pytest.fixture
async def model():
    async with init(CatalogItem, skip_search_indexes=True):
        yield CatalogItem


def test_text_query_builds_a_query_stage_not_a_query_vector(
    model: type[CatalogItem],
) -> None:
    query = model.find_all().vector_search(
        "running footwear", path=model.description, limit=3, num_candidates=30
    )

    assert query.build_aggregation_pipeline() == [
        {
            "$vectorSearch": {
                "index": "auto_index",
                "path": "description",
                "query": "running footwear",
                "numCandidates": 30,
                "limit": 3,
            }
        }
    ]


def test_text_query_without_num_candidates_is_exact(
    model: type[CatalogItem],
) -> None:
    stage = (
        model.find_all()
        .vector_search("shoes", path=model.description, limit=3)
        .build_aggregation_pipeline()[0]["$vectorSearch"]
    )

    assert stage["exact"] is True
    assert "numCandidates" not in stage


def test_text_query_prefilter_uses_the_declared_filters(
    model: type[CatalogItem],
) -> None:
    query = model.find(model.category == "shoes").vector_search(
        "running", path=model.description, limit=3
    )

    assert query.build_aggregation_pipeline()[0]["$vectorSearch"][
        "filter"
    ] == {"category": "shoes"}
    with pytest.raises(
        VectorFilterNotAllowedError, match="description"
    ) as caught:
        model.find(model.description == "x").vector_search(
            "running", path=model.description, limit=3
        )
    assert caught.value.beanie_hint


def test_text_query_needs_an_auto_embed_index(
    model: type[CatalogItem],
) -> None:
    with pytest.raises(QueryError, match="text") as caught:
        model.find_all().vector_search(
            "some text", path=model.embedding, limit=3
        )
    assert caught.value.beanie_hint


def test_vector_query_needs_a_vector_index(model: type[CatalogItem]) -> None:
    with pytest.raises(QueryError, match="vector") as caught:
        model.find_all().vector_search(
            [0.1, 0.2, 0.3], path=model.description, limit=3
        )
    assert caught.value.beanie_hint


def test_score_field_works_with_text_queries(model: type[CatalogItem]) -> None:
    query = model.find_all(
        projection_model=CatalogItemProjection
    ).vector_search("shoes", path=model.description, limit=3)

    assert query.build_aggregation_pipeline()[1] == {
        "$addFields": {"score": {"$meta": "vectorSearchScore"}}
    }


class AtlasProduct(Document):
    description: str
    category: str = "misc"

    class Settings:
        search_indexes = [
            AutoEmbedIndex(
                name="auto_index",
                path="description",
                model="voyage-4",
                filters=["category"],
            )
        ]


class AtlasProductProjection(AtlasProduct):
    score: float = VectorSearchScore()


async def _with_rate_limit_retries(run: Callable[[], Awaitable[T]]) -> T:
    # Atlas embeds each text query itself and the free tier rate limits it.
    for _ in range(10):
        try:
            return await run()
        except OperationFailure as error:
            if "rate limit" not in str(error):
                raise
            await asyncio.sleep(20)
    raise AssertionError("still rate limited after 10 attempts")


@pytest.mark.atlas
async def test_auto_embed_end_to_end() -> None:
    """Needs a real Atlas cluster: mongodb-atlas-local cannot run autoEmbed."""
    uri = os.environ.get("BEANIE_ATLAS_URI")
    if not uri:
        pytest.skip("set BEANIE_ATLAS_URI to run against a real Atlas cluster")

    db_name = unique_database_name("auto_embed")
    async with AsyncMongoClient(uri) as client:
        database = client[db_name]
        try:
            await init_on(
                database,
                AtlasProduct,
                wait_for_search_indexes=True,
                search_index_timeout=600,
            )
            await AtlasProduct.insert_many(
                [
                    AtlasProduct(
                        description="red running shoes for the road",
                        category="shoes",
                    ),
                    AtlasProduct(
                        description="lightweight trail sneakers",
                        category="shoes",
                    ),
                    AtlasProduct(
                        description="a recipe for tomato soup",
                        category="food",
                    ),
                ]
            )

            results: list[AtlasProductProjection] = []
            for _ in range(30):
                try:
                    results = await (
                        AtlasProduct.find_all(
                            projection_model=AtlasProductProjection
                        )
                        .vector_search(
                            "running footwear",
                            path=AtlasProduct.description,
                            limit=2,
                            num_candidates=20,
                        )
                        .to_list()
                    )
                except OperationFailure as error:
                    if "rate limit" not in str(error):
                        raise
                    await asyncio.sleep(20)
                    continue
                if len(results) == 2:
                    break
                await asyncio.sleep(10)

            assert {row.description for row in results} == {
                "red running shoes for the road",
                "lightweight trail sneakers",
            }
            assert all(row.score > 0 for row in results)

            filtered = await _with_rate_limit_retries(
                AtlasProduct.find(AtlasProduct.category == "food")
                .vector_search(
                    "running footwear",
                    path=AtlasProduct.description,
                    limit=3,
                    num_candidates=20,
                )
                .to_list
            )
            assert [row.description for row in filtered] == [
                "a recipe for tomato soup"
            ]

            shoe = await AtlasProduct.find_one(
                AtlasProduct.description == "red running shoes for the road"
            )
            assert shoe is not None
            similar = await _with_rate_limit_retries(
                shoe.find_similar(limit=1, num_candidates=20).to_list
            )
            assert [row.description for row in similar] == [
                "lightweight trail sneakers"
            ]
        finally:
            await client.drop_database(db_name)

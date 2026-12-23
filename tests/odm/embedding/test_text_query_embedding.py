"""Text vector_search(): lazy embed_query, pipeline building, cache keys, and Atlas e2e."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from pymongo.errors import OperationFailure

from beanie import Document, search
from beanie._odm.fields import SearchIndex, VectorIndex
from beanie._odm.utils.driver_errors import OperationFailureDriverError
from beanie.exceptions import ExternalError, QueryError
from tests.support.database import init, require_atlas_search
from tests.support.embedding import RecordingEmbedder
from tests.support.process import REPOSITORY
from tests.support.search import eventually

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


class SearchableItem(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        use_cache = True
        use_state_management = True
        search_indexes = [
            VectorIndex(
                name="text_query_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            ),
            SearchIndex(name="text_query_search", dynamic=True),
        ]


@pytest.fixture
async def model():
    EMBEDDER.reset()
    async with init(SearchableItem, skip_search_indexes=True):
        yield SearchableItem


def test_text_on_an_embedder_path_is_not_embedded_while_building(
    model: type[SearchableItem],
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )

    assert query is not None
    assert EMBEDDER.calls == []


async def test_the_query_text_is_embedded_when_the_query_is_resolved(
    model: type[SearchableItem],
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3, num_candidates=30
    )

    resolved = await query.resolve_query_text()

    assert [call[0] for call in EMBEDDER.calls] == ["query"]
    assert EMBEDDER.calls[0][1] == ["running shoes"]
    assert EMBEDDER.calls[0][2] == {"truncate": True}
    assert resolved.build_aggregation_pipeline() == [
        {
            "$vectorSearch": {
                "index": "text_query_index",
                "path": "embedding",
                "queryVector": [13.0, float(ord("r")), 0.0],
                "numCandidates": 30,
                "limit": 3,
            }
        }
    ]


async def test_resolving_the_resolved_query_embeds_once(
    model: type[SearchableItem],
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )

    resolved = await query.resolve_query_text()
    again = await resolved.resolve_query_text()

    assert again is resolved
    assert len(EMBEDDER.calls) == 1


async def test_resolving_does_not_change_the_query(
    model: type[SearchableItem],
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )
    spec = query.spec

    resolved = await query.resolve_query_text()

    assert resolved is not query
    assert query.spec is spec
    assert query.spec.source is not None
    assert "queryVector" not in query.spec.source.stage["$vectorSearch"]
    with pytest.raises(QueryError, match="embed") as caught:
        query.build_aggregation_pipeline()
    assert caught.value.beanie_hint


def test_building_a_pipeline_before_the_text_is_embedded_fails_clearly(
    model: type[SearchableItem],
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )

    with pytest.raises(QueryError, match="embed") as caught:
        query.build_aggregation_pipeline()
    assert caught.value.beanie_hint
    with pytest.raises(QueryError, match="embed") as caught_agg:
        query.aggregate([{"$limit": 1}])
    assert caught_agg.value.beanie_hint


def test_a_vector_is_still_used_as_given(model: type[SearchableItem]) -> None:
    query = model.find_all().vector_search(
        [0.1, 0.2, 0.3], path=model.embedding, limit=3
    )

    assert query.build_aggregation_pipeline()[0]["$vectorSearch"][
        "queryVector"
    ] == [0.1, 0.2, 0.3]
    assert EMBEDDER.calls == []


def test_the_cache_key_tells_different_searches_apart(
    model: type[SearchableItem],
) -> None:
    one = model.find_all().vector_search(
        [0.1, 0.2, 0.3], path=model.embedding, limit=3
    )
    other = model.find_all().vector_search(
        [0.9, 0.8, 0.7], path=model.embedding, limit=3
    )
    text_a = model.find_all().vector_search("a", path=model.embedding, limit=3)
    text_b = model.find_all().vector_search("b", path=model.embedding, limit=3)
    plain = model.find_all()
    full_text = model.find_all().search(
        search.SearchText("x", path="description")
    )
    full_text_other = model.find_all().search(
        search.SearchText("y", path="description")
    )

    keys = {
        one._cache_key,
        other._cache_key,
        text_a._cache_key,
        text_b._cache_key,
        plain._cache_key,
        full_text._cache_key,
        full_text_other._cache_key,
    }
    assert len(keys) == 7


@pytest.mark.atlas
async def test_text_query_end_to_end() -> None:
    await require_atlas_search()
    EMBEDDER.reset()
    async with init(SearchableItem, wait_for_search_indexes=True):
        await SearchableItem.insert_many(
            [
                SearchableItem(description="a"),
                SearchableItem(description="zzzzzzzzzz"),
            ]
        )
        assert len(EMBEDDER.calls) == 1

        results = await eventually(
            lambda: (
                SearchableItem.find_all(ignore_cache=True)
                .vector_search("b", path=SearchableItem.embedding, limit=1)
                .to_list()
            ),
            lambda rows: len(rows) > 0,
            "the vector index did not see the documents",
        )

        # "b" embeds to [1, ord("b"), 0]: much closer to "a" than to "zzzzzzzzzz"
        assert [row.description for row in results] == ["a"]


async def test_every_run_of_the_query_calls_the_model_and_a_resolved_query_does_not(
    model: type[SearchableItem],
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )

    await query.resolve_query_text()
    await query.resolve_query_text()
    assert len(EMBEDDER.calls) == 2

    EMBEDDER.calls.clear()
    ready = await query.resolve_query_text()
    for _ in range(3):
        again = await ready.resolve_query_text()
        assert again is ready
    assert len(EMBEDDER.calls) == 1


async def _run_to_list(query: Any) -> Any:
    return await query.to_list()


async def _run_async_for(query: Any) -> Any:
    return [item async for item in query]


async def _run_count(query: Any) -> Any:
    return await query.count()


async def _run_exists(query: Any) -> Any:
    return await query.exists()


async def _run_distinct(query: Any) -> Any:
    return await query.distinct("description")


async def _run_first_or_none(query: Any) -> Any:
    return await query.first_or_none()


RUNS: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "to_list": _run_to_list,
    "async_for": _run_async_for,
    "count": _run_count,
    "exists": _run_exists,
    "distinct": _run_distinct,
    "first_or_none": _run_first_or_none,
}


async def _run_and_let_the_server_refuse(
    run: Callable[[Any], Awaitable[Any]], query: Any
) -> None:
    # A server without Atlas Search refuses $vectorSearch after the text was
    # embedded; only that refusal is accepted, any other error fails the test.
    refusal = None
    try:
        await run(query)
    except (ExternalError, OperationFailure) as error:
        refusal = str(error.__cause__)
    assert refusal is None or "vectorSearch" in refusal


@pytest.mark.parametrize("name", sorted(RUNS))
async def test_a_real_run_of_a_text_query_calls_the_model_once_per_run(
    model: type[SearchableItem], name: str
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )

    await _run_and_let_the_server_refuse(RUNS[name], query)
    assert len(EMBEDDER.calls) == 1
    await _run_and_let_the_server_refuse(RUNS[name], query)
    assert len(EMBEDDER.calls) == 2


@pytest.mark.parametrize("name", sorted(RUNS))
async def test_a_real_run_of_a_resolved_query_does_not_call_the_model(
    model: type[SearchableItem], name: str
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )
    ready = await query.resolve_query_text()
    EMBEDDER.calls.clear()

    await _run_and_let_the_server_refuse(RUNS[name], ready)
    await _run_and_let_the_server_refuse(RUNS[name], ready)
    assert EMBEDDER.calls == []


@pytest.mark.parametrize("key", ["$bad", "a..b", "a.$x", ""])
async def test_a_distinct_of_a_key_the_server_refuses_does_not_embed_the_text(
    model: type[SearchableItem], key: str
) -> None:
    query = model.find_all().vector_search(
        "running shoes", path=model.embedding, limit=3
    )
    with pytest.raises(OperationFailureDriverError) as caught:
        await query.distinct(key)
    assert str(caught.value)
    assert caught.value.beanie_hint
    assert EMBEDDER.calls == []


def test_the_docs_say_that_every_run_embeds_again() -> None:
    page = (REPOSITORY / "docs" / "odm" / "vector-search.md").read_text(
        encoding="utf-8"
    )
    assert "Every run of a text search calls the embedder again" in page
    assert "resolve_query_text()" in page

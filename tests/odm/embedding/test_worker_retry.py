"""Embedding worker retry behavior for transient vs permanent provider errors."""

import asyncio
from collections.abc import Sequence
from typing import Any

import httpx2
import pytest
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError

from beanie import Document
from beanie._odm.embedding import _require_embedding_indexes
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import _Worker
from beanie.exceptions import EmbeddingDimensionError
from tests.support.database import init, require_replica_set
from tests.support.embedding import EmbedResult, RunningWorker, wait_until

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]


class FlakyEmbedder:
    """Protocol embedder that raises `error` for the first `failures` calls."""

    dimensions = 3

    def __init__(
        self, error: Exception | None = None, failures: int = 0
    ) -> None:
        self.error = error
        self.failures = failures
        self.calls = 0

    def configure(self, error: Exception | None, failures: int) -> None:
        self.error = error
        self.failures = failures
        self.calls = 0

    async def embed_documents(
        self,
        documents: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        texts = [documents] if isinstance(documents, str) else list(documents)
        self.calls += 1
        if self.error is not None and self.calls <= self.failures:
            raise self.error
        return EmbedResult([[1.0, 2.0, 3.0] for _ in texts])

    async def embed_query(
        self,
        query: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        return await self.embed_documents(query, settings=settings)


EMBEDDER = FlakyEmbedder()


class RetryArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="retry_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


def _http(status: int) -> ModelHTTPError:
    return ModelHTTPError(status_code=status, model_name="m", body=None)


TRANSIENT: list[Exception] = [
    OSError("network down"),
    ConnectionResetError("reset"),
    TimeoutError("slow"),
    httpx2.ConnectError("no route"),
    httpx2.ReadTimeout("slow"),
    ModelAPIError(model_name="m", message="connection failed"),
    _http(429),
    _http(500),
    _http(503),
]

PERMANENT: list[Exception] = [
    TypeError("a bug"),
    AttributeError("a bug"),
    KeyError("a bug"),
    _http(400),
    _http(401),
    _http(403),
    _http(404),
]


async def test_transient_errors_are_retried_and_succeed() -> None:
    async with init(RetryArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)

        async def run_one(error: Exception) -> tuple[int, list[list[float]]]:
            provider = FlakyEmbedder(error, failures=1)
            index = VectorIndex(
                name="retry_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=provider,
                on_overflow="truncate",
            )
            worker = _Worker(RetryArticle, [index], 10, 0.1, retries=2)
            vectors = await worker._embed(index, ["a text"])
            return provider.calls, vectors

        # Run all transient error cases concurrently so the single 0.5s backoff overlaps.
        results = await asyncio.gather(*(run_one(err) for err in TRANSIENT))
        for calls, vectors in results:
            assert calls == 2
            assert vectors == [[1.0, 2.0, 3.0]]


@pytest.mark.parametrize("error", PERMANENT, ids=repr)
async def test_permanent_error_fails_immediately_without_retry(
    error: Exception,
) -> None:
    EMBEDDER.configure(error, failures=2)
    async with init(RetryArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _Worker(
            RetryArticle,
            _require_embedding_indexes(RetryArticle),
            10,
            0.1,
            retries=3,
        )
        with pytest.raises(type(error)):
            await worker._embed(worker.indexes[0], ["a text"])
        assert EMBEDDER.calls == 1


async def test_exhausted_transient_error_is_raised() -> None:
    EMBEDDER.configure(OSError("down"), failures=99)
    async with init(RetryArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _Worker(
            RetryArticle,
            _require_embedding_indexes(RetryArticle),
            10,
            0.1,
            retries=1,
        )
        with pytest.raises(OSError, match="down"):
            await worker._embed(worker.indexes[0], ["a text"])
        assert EMBEDDER.calls == 2


async def test_dimension_error_is_never_retried() -> None:
    EMBEDDER.configure(
        EmbeddingDimensionError("wrong dims", hint="check dims"), failures=2
    )
    async with init(RetryArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _Worker(
            RetryArticle,
            _require_embedding_indexes(RetryArticle),
            10,
            0.1,
            retries=3,
        )
        with pytest.raises(EmbeddingDimensionError):
            await worker._embed(worker.indexes[0], ["a text"])
        assert EMBEDDER.calls == 1


async def test_running_worker_retries_timeout_and_embeds_document() -> None:
    EMBEDDER.configure(TimeoutError("temporary timeout"), failures=1)
    async with init(RetryArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = RetryArticle.get_pymongo_collection()
        async with RunningWorker(RetryArticle, retries=2):
            inserted = await collection.insert_one({"description": "hello"})

            async def done() -> bool:
                row = await collection.find_one({"_id": inserted.inserted_id})
                return row is not None and row.get("embedding") == [
                    1.0,
                    2.0,
                    3.0,
                ]

            await wait_until(done)
        assert EMBEDDER.calls == 2

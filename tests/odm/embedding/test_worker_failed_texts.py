"""Embedding worker batch bisection, failed-text recording, and consecutive-refusal stop."""

import logging
from collections.abc import Sequence
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelHTTPError

from beanie import Document
from beanie._odm.embedding import _require_embedding_indexes
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import TOKEN_COLLECTION, _Worker
from beanie.exceptions import EmbeddingDimensionError
from tests.support.database import init, require_replica_set
from tests.support.embedding import EmbedResult, RunningWorker, wait_until

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]

POISON = "POISON"


class PickyEmbedder:
    """Protocol embedder that raises `error` on any batch containing POISON."""

    dimensions = 3

    def __init__(self, error: Exception | None = None) -> None:
        self.error: Exception = error or ValueError("400: text refused")
        self.calls: list[list[str]] = []

    def reset(self, error: Exception | None = None) -> None:
        self.calls.clear()
        self.error = error or ValueError("400: text refused")

    async def embed_documents(
        self,
        documents: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        batch = [documents] if isinstance(documents, str) else list(documents)
        self.calls.append(batch)
        if any(POISON in text for text in batch):
            raise self.error
        return EmbedResult([[float(len(text)), 1.0, 0.0] for text in batch])

    async def embed_query(
        self,
        query: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        return await self.embed_documents(query, settings=settings)


EMBEDDER = PickyEmbedder()


class ReviewNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="review_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


def _failed_id() -> str:
    return f"{ReviewNote.get_pymongo_collection().name}:failed"


async def _worker(retries: int = 0) -> _Worker:
    worker = _Worker(
        ReviewNote, _require_embedding_indexes(ReviewNote), 10, 0.2, retries
    )
    await worker.acquire_lease()
    return worker


async def _insert(*texts: str) -> list[Any]:
    result = await ReviewNote.get_pymongo_collection().insert_many(
        [{"description": text} for text in texts]
    )
    return list(result.inserted_ids)


def _pend(worker: _Worker, ids: list[Any], texts: list[str]) -> None:
    index = worker.indexes[0]
    for doc_id, text in zip(ids, texts, strict=True):
        worker.pending[doc_id, index.name] = (text, index)


async def _stored(doc_id: Any) -> dict[str, Any]:
    row = await ReviewNote.get_pymongo_collection().find_one({"_id": doc_id})
    assert row is not None
    return row


async def _failed_ids(db: Any) -> list[Any]:
    row = await db.database[TOKEN_COLLECTION].find_one({"_id": _failed_id()})
    return [] if row is None else row["ids"]


# --------------------------------------------------- batch bisection


async def test_refused_text_does_not_stop_batch() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert("one", f"{POISON} two", "three")
        worker = await _worker()
        _pend(worker, ids, ["one", f"{POISON} two", "three"])

        await worker.flush()

        assert (await _stored(ids[0]))["embedding"] is not None
        assert (await _stored(ids[2]))["embedding"] is not None
        assert "embedding" not in await _stored(ids[1])
        assert await _failed_ids(db) == [ids[1]]
        assert worker.pending == {}


async def test_bisection_limits_provider_calls() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        texts = [f"text {n}" for n in range(8)]
        texts[5] = f"{POISON} five"
        ids = await _insert(*texts)
        worker = await _worker()
        _pend(worker, ids, texts)

        await worker.flush()

        assert await _failed_ids(db) == [ids[5]]
        assert len(EMBEDDER.calls) <= 1 + 2 * 3 + 1
        for doc_id in ids[:5] + ids[6:]:
            assert (await _stored(doc_id))["embedding"] is not None


async def test_batch_where_every_text_is_refused_stops_worker() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        texts = [f"{POISON} {n}" for n in range(3)]
        ids = await _insert(*texts)
        worker = await _worker()
        _pend(worker, ids, texts)

        with pytest.raises(ValueError, match="400"):
            await worker.flush()

        assert await _failed_ids(db) == []


@pytest.mark.parametrize(
    "texts",
    [
        ["a", "b", f"{POISON} c", f"{POISON} d"],
        [f"{POISON} a", f"{POISON} b", "c", "d"],
        ["a", f"{POISON} b", f"{POISON} c"],
        ["a", f"{POISON} b", f"{POISON} c", "d", f"{POISON} e", "f"],
    ],
    ids=["last_two", "first_two", "middle_two_of_three", "scattered"],
)
async def test_adjacent_and_scattered_refused_texts_are_isolated(
    texts: list[str],
) -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert(*texts)
        worker = await _worker()
        _pend(worker, ids, texts)

        await worker.flush()

        bad = [i for i, text in zip(ids, texts, strict=True) if POISON in text]
        assert sorted(await _failed_ids(db)) == sorted(bad)
        for doc_id, text in zip(ids, texts, strict=True):
            if POISON not in text:
                assert (await _stored(doc_id))["embedding"] is not None


async def test_five_consecutive_single_refused_flushes_stop_worker() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = await _worker()
        for round_num in range(1, 6):
            ids = await _insert(f"{POISON} {round_num}")
            _pend(worker, ids, [f"{POISON} {round_num}"])
            if round_num < 5:
                await worker.flush()
            else:
                with pytest.raises(ValueError, match="400"):
                    await worker.flush()


async def test_good_flush_resets_refused_flush_counter() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = await _worker()
        for round_num in range(1, 13):
            text = "fine" if round_num % 3 == 0 else f"{POISON} {round_num}"
            ids = await _insert(text)
            _pend(worker, ids, [text])
            await worker.flush()
        assert len(await _failed_ids(db)) == 8


@pytest.mark.parametrize("status", [400, 413, 422])
async def test_http_text_refusal_status_is_split_out(status: int) -> None:
    EMBEDDER.reset(
        ModelHTTPError(status_code=status, model_name="m", body=None)
    )
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert("fine", f"{POISON} bad")
        worker = await _worker()
        _pend(worker, ids, ["fine", f"{POISON} bad"])
        await worker.flush()
        assert await _failed_ids(db) == [ids[1]]


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_auth_or_model_http_refusal_stops_worker(status: int) -> None:
    EMBEDDER.reset(
        ModelHTTPError(status_code=status, model_name="m", body=None)
    )
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert("fine", f"{POISON} bad")
        worker = await _worker()
        _pend(worker, ids, ["fine", f"{POISON} bad"])
        with pytest.raises(ModelHTTPError):
            await worker.flush()
        assert await _failed_ids(db) == []


async def test_refused_id_recorded_once() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert(f"{POISON} again")
        for _ in range(2):
            worker = await _worker()
            _pend(worker, ids, [f"{POISON} again"])
            await worker.flush()
            await worker.release_lease()
        assert await _failed_ids(db) == ids


async def test_refused_text_is_logged_with_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert(f"{POISON} logged")
        worker = await _worker()
        _pend(worker, ids, [f"{POISON} logged"])
        with caplog.at_level(
            logging.WARNING, logger="beanie.embedding_worker"
        ):
            await worker.flush()
        assert str(ids[0]) in caplog.text
        assert _failed_id() in caplog.text


async def test_failed_document_stores_error_kind_not_text() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert(f"{POISON} secret text")
        worker = await _worker()
        _pend(worker, ids, [f"{POISON} secret text"])
        await worker.flush()
        row = await db.database[TOKEN_COLLECTION].find_one(
            {"_id": _failed_id()}
        )
        assert row is not None
        assert "secret text" not in repr(row)
        assert row["last_error"] == "ValueError"


async def test_dimension_mismatch_stops_worker_without_recording_failed() -> (
    None
):
    EMBEDDER.reset(EmbeddingDimensionError("wrong size", hint="check dims"))
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert("short")
        worker = await _worker()
        _pend(worker, ids, [f"{POISON} short"])
        with pytest.raises(EmbeddingDimensionError):
            await worker.flush()
        assert await _failed_ids(db) == []


async def test_transient_error_stops_worker_without_recording_failed() -> None:
    EMBEDDER.reset(OSError("network down"))
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        ids = await _insert("short")
        worker = await _worker(retries=0)
        _pend(worker, ids, [f"{POISON} short"])
        with pytest.raises(OSError, match="network down"):
            await worker.flush()
        assert await _failed_ids(db) == []


# --------------------------------------------------- full worker loop


async def test_worker_continues_after_refused_text() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        async with RunningWorker(ReviewNote, retries=0) as running:
            ids = await _insert("good one", f"{POISON} bad one", "good two")

            async def done() -> bool:
                rows = [await _stored(doc_id) for doc_id in (ids[0], ids[2])]
                return all(row.get("embedding") for row in rows) and bool(
                    await _failed_ids(db)
                )

            await wait_until(done)
            assert not running.task.done()
            assert await _failed_ids(db) == [ids[1]]

            later = await _insert("good three")

            async def later_done() -> bool:
                return bool((await _stored(later[0])).get("embedding"))

            await wait_until(later_done)


async def test_position_is_saved_after_refused_text() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = ReviewNote.get_pymongo_collection()
        async with RunningWorker(ReviewNote, retries=0):
            await _insert(f"{POISON} only")

            async def saved() -> bool:
                row = await db.database[TOKEN_COLLECTION].find_one(
                    {"_id": collection.name}
                )
                return bool(await _failed_ids(db)) and row is not None

            await wait_until(saved)


async def test_start_position_is_saved_when_stream_opens() -> None:
    EMBEDDER.reset()
    async with init(ReviewNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = ReviewNote.get_pymongo_collection()
        async with RunningWorker(ReviewNote, retries=0):
            row = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": collection.name}
            )
            assert row is not None
            assert row["token"] is not None

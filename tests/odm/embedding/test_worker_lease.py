"""Embedding worker lease lifecycle: exclusivity, renewal, expiry takeover, lease loss, and guarded writes."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pymongo.errors import OperationFailure

from beanie import Document
from beanie._odm.embedding import _require_embedding_indexes
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import (
    TOKEN_COLLECTION,
    _Worker,
    run_embedding_worker,
)
from beanie.exceptions import EmbeddingWorkerRunningError
from tests.support.database import init, require_replica_set
from tests.support.embedding import RecordingEmbedder, RunningWorker

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]

EMBEDDER = RecordingEmbedder()


class LeasedArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="leased_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
                fingerprint="embedding_hash",
            )
        ]


class UnhashedArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="unhashed_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


def _lease_id(model: type[Document] = LeasedArticle) -> str:
    return f"{model.get_pymongo_collection().name}:lease"


def _token_id(model: type[Document] = LeasedArticle) -> str:
    return model.get_pymongo_collection().name


def _worker(model: type[Document] = LeasedArticle, **options: Any) -> _Worker:
    return _Worker(
        model, _require_embedding_indexes(model), 10, 0.2, 3, **options
    )


async def _take_over(db: Any, model: type[Document] = LeasedArticle) -> None:
    await db.database[TOKEN_COLLECTION].replace_one(
        {"_id": _lease_id(model)},
        {
            "owner": "another worker",
            "expires_at": datetime.now(UTC) + timedelta(seconds=60),
        },
    )


async def _saved_token(db: Any, model: type[Document] = LeasedArticle) -> Any:
    row = await db.database[TOKEN_COLLECTION].find_one(
        {"_id": _token_id(model)}
    )
    return None if row is None else row["token"]


# ------------------------------------------------------- lease exclusivity


async def test_second_worker_on_same_collection_is_refused() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        async with RunningWorker(LeasedArticle):
            with pytest.raises(EmbeddingWorkerRunningError) as caught:
                await run_embedding_worker(LeasedArticle)
            assert _lease_id() in str(caught.value)
            assert caught.value.beanie_hint


async def test_lease_is_released_when_worker_stops() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        async with RunningWorker(LeasedArticle):
            pass
        assert (
            await db.database[TOKEN_COLLECTION].count_documents(
                {"_id": _lease_id()}
            )
            == 0
        )

        async with RunningWorker(LeasedArticle):
            assert (
                await db.database[TOKEN_COLLECTION].count_documents(
                    {"_id": _lease_id()}
                )
                == 1
            )


async def test_expired_lease_is_taken_over() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        await db.database[TOKEN_COLLECTION].insert_one(
            {
                "_id": _lease_id(),
                "owner": "a worker that died",
                "expires_at": datetime.now(UTC) - timedelta(seconds=5),
            }
        )
        async with RunningWorker(LeasedArticle):
            lease = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": _lease_id()}
            )
            assert lease is not None
            assert lease["owner"] != "a worker that died"


async def test_workers_of_different_collections_do_not_block_each_other() -> (
    None
):
    async with init(
        LeasedArticle, UnhashedArticle, skip_search_indexes=True
    ) as db:
        await require_replica_set(db.client)
        async with (
            RunningWorker(LeasedArticle),
            RunningWorker(UnhashedArticle),
        ):
            assert (
                await db.database[TOKEN_COLLECTION].count_documents(
                    {"_id": _lease_id(LeasedArticle)}
                )
                == 1
            )
            assert (
                await db.database[TOKEN_COLLECTION].count_documents(
                    {"_id": _lease_id(UnhashedArticle)}
                )
                == 1
            )


async def test_lease_is_renewed_before_it_runs_out() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _worker(lease_seconds=30)
        await worker.acquire_lease()
        try:
            before_row = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": _lease_id()}
            )
            assert before_row is not None
            await asyncio.sleep(0.05)
            await worker.renew_lease()
            after_row = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": _lease_id()}
            )
            assert after_row is not None
            assert after_row["expires_at"] > before_row["expires_at"]
        finally:
            await worker.release_lease()


async def test_worker_that_lost_lease_refuses_renewal_and_keeps_new_owner() -> (
    None
):
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _worker(lease_seconds=30)
        await worker.acquire_lease()
        await _take_over(db)
        with pytest.raises(EmbeddingWorkerRunningError) as caught:
            await worker.renew_lease()
        assert caught.value.beanie_hint
        await worker.release_lease()
        lease = await db.database[TOKEN_COLLECTION].find_one(
            {"_id": _lease_id()}
        )
        assert lease is not None
        assert lease["owner"] == "another worker"


async def test_lease_is_not_removed_by_worker_that_failed_to_start() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        async with RunningWorker(LeasedArticle):
            with pytest.raises(EmbeddingWorkerRunningError):
                await run_embedding_worker(LeasedArticle)
            lease = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": _lease_id()}
            )
            assert lease is not None


async def test_index_without_fingerprint_logs_warning_at_start(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(UnhashedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        with caplog.at_level(
            logging.WARNING, logger="beanie.embedding_worker"
        ):
            async with RunningWorker(UnhashedArticle):
                pass
        assert "fingerprint" in caplog.text
        assert "replace" in caplog.text


async def test_index_with_fingerprint_does_not_log_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        with caplog.at_level(
            logging.WARNING, logger="beanie.embedding_worker"
        ):
            async with RunningWorker(LeasedArticle):
                pass
        assert "fingerprint" not in caplog.text


async def test_worker_that_loses_lease_while_running_stops() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        started = asyncio.Event()
        task = asyncio.create_task(
            run_embedding_worker(
                LeasedArticle,
                batch_size=10,
                max_wait=0.2,
                lease_seconds=1.0,
                started=started,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=15)
        await _take_over(db)
        with pytest.raises(EmbeddingWorkerRunningError) as caught:
            await asyncio.wait_for(task, timeout=10)
        assert caught.value.beanie_hint
        lease = await db.database[TOKEN_COLLECTION].find_one(
            {"_id": _lease_id()}
        )
        assert lease is not None
        assert lease["owner"] == "another worker"


async def test_running_worker_keeps_lease_longer_than_one_period() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        async with RunningWorker(LeasedArticle, lease_seconds=1.5):
            await asyncio.sleep(2.0)
            with pytest.raises(EmbeddingWorkerRunningError):
                async with asyncio.timeout(10):
                    await run_embedding_worker(LeasedArticle)


# -------------------------------------------- failing & hanging renewals


class _FailingRenewalWorker(_Worker):
    """Worker subclass whose renew_lease fails with OperationFailure."""

    def __init__(
        self,
        *args: Any,
        failures: int | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.failures = failures
        self.renewal_calls: list[int] = []

    async def renew_lease(self) -> None:
        self.renewal_calls.append(1)
        if self.failures is None or len(self.renewal_calls) <= self.failures:
            raise OperationFailure("the server is not reachable")
        await super().renew_lease()


class _HangingRenewalWorker(_Worker):
    """Worker subclass whose renew_lease hangs past the lease term."""

    async def renew_lease(self) -> None:
        await asyncio.sleep(60)


async def _start_worker(worker: _Worker) -> asyncio.Task[None]:
    started = asyncio.Event()
    task = asyncio.create_task(worker.run(started))
    await asyncio.wait_for(started.wait(), timeout=15)
    return task


async def _stop_task(task: asyncio.Task[None]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_failing_renewal_is_retried_and_worker_continues(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _FailingRenewalWorker(
            LeasedArticle,
            _require_embedding_indexes(LeasedArticle),
            10,
            0.2,
            3,
            lease_seconds=1.2,
            failures=2,
        )
        with caplog.at_level(
            logging.WARNING, logger="beanie.embedding_worker"
        ):
            task = await _start_worker(worker)
            try:
                async with asyncio.timeout(10):
                    while len(worker.renewal_calls) < 3:
                        await asyncio.sleep(0.05)
                await asyncio.sleep(0.1)
                assert not task.done()
            finally:
                await _stop_task(task)
        assert "renew" in caplog.text
        assert worker.lease_lost is None


async def test_renewal_that_keeps_failing_stops_worker_with_cause() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _FailingRenewalWorker(
            LeasedArticle,
            _require_embedding_indexes(LeasedArticle),
            10,
            0.2,
            3,
            lease_seconds=0.9,
            failures=None,
        )
        task = await _start_worker(worker)
        with pytest.raises(EmbeddingWorkerRunningError) as caught:
            await asyncio.wait_for(task, timeout=10)
        assert "renew" in str(caught.value)
        assert caught.value.beanie_hint
        assert isinstance(caught.value.__cause__, OperationFailure)
        assert len(worker.renewal_calls) >= 2


async def test_worker_gives_up_only_after_lease_term() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _FailingRenewalWorker(
            LeasedArticle,
            _require_embedding_indexes(LeasedArticle),
            10,
            0.2,
            3,
            lease_seconds=1.2,
            failures=None,
        )
        started_at = asyncio.get_running_loop().time()
        task = await _start_worker(worker)
        with pytest.raises(EmbeddingWorkerRunningError):
            await asyncio.wait_for(task, timeout=10)
        assert asyncio.get_running_loop().time() - started_at >= 1.2


async def test_hanging_renewal_stops_worker_at_lease_term() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _HangingRenewalWorker(
            LeasedArticle,
            _require_embedding_indexes(LeasedArticle),
            10,
            0.2,
            3,
            lease_seconds=1.0,
        )
        started_at = asyncio.get_running_loop().time()
        task = await _start_worker(worker)
        with pytest.raises(EmbeddingWorkerRunningError) as caught:
            await asyncio.wait_for(task, timeout=5)
        assert "renew" in str(caught.value)
        assert caught.value.beanie_hint
        assert asyncio.get_running_loop().time() - started_at < 3.0


# ----------------------------------------- lease-guarded token & vector writes


async def test_lease_owner_saves_position() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _worker()
        await worker.acquire_lease()
        try:
            await worker.save_token({"_data": "one"})
            assert await _saved_token(db) == {"_data": "one"}
            await worker.save_token({"_data": "two"})
            assert await _saved_token(db) == {"_data": "two"}
        finally:
            await worker.release_lease()


async def test_worker_without_lease_does_not_overwrite_position() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        old = _worker()
        await old.acquire_lease()
        await old.save_token({"_data": "old"})
        await _take_over(db)
        await db.database[TOKEN_COLLECTION].replace_one(
            {"_id": _token_id()}, {"token": {"_data": "new"}}
        )

        with pytest.raises(EmbeddingWorkerRunningError) as caught:
            await old.save_token({"_data": "older"})
        assert caught.value.beanie_hint

        assert await _saved_token(db) == {"_data": "new"}
        lease = await db.database[TOKEN_COLLECTION].find_one(
            {"_id": _lease_id()}
        )
        assert lease is not None
        assert lease["owner"] == "another worker"


async def test_worker_whose_lease_term_passed_does_not_embed() -> None:
    EMBEDDER.reset()
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _worker(lease_seconds=0.3)
        await worker.acquire_lease()
        collection = LeasedArticle.get_pymongo_collection()
        result = await collection.insert_one({"description": "a text"})
        index = worker.indexes[0]
        worker.pending[result.inserted_id, index.name] = ("a text", index)
        await asyncio.sleep(0.5)

        with pytest.raises(EmbeddingWorkerRunningError) as caught:
            await worker.flush()
        assert caught.value.beanie_hint
        assert EMBEDDER.calls == []
        row = await collection.find_one({"_id": result.inserted_id})
        assert row is not None
        assert "embedding" not in row


async def test_worker_whose_lease_term_passed_does_not_save_position() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _worker(lease_seconds=0.3)
        await worker.acquire_lease()
        await asyncio.sleep(0.5)
        with pytest.raises(EmbeddingWorkerRunningError) as caught:
            await worker.save_token({"_data": "late"})
        assert caught.value.beanie_hint
        assert await _saved_token(db) is None


async def test_renewal_grants_new_lease_term() -> None:
    async with init(LeasedArticle, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _worker(lease_seconds=0.6)
        await worker.acquire_lease()
        try:
            await asyncio.sleep(0.4)
            await worker.renew_lease()
            await asyncio.sleep(0.4)
            await worker.save_token({"_data": "in term"})
            assert await _saved_token(db) == {"_data": "in term"}
        finally:
            await worker.release_lease()

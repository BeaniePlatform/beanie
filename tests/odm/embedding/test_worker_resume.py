"""Embedding worker resume-token persistence, error-code classification, and recovery."""

import asyncio
from typing import Any

import pytest
from pymongo.errors import OperationFailure

from beanie import Document
from beanie._odm.embedding import _require_embedding_indexes
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import TOKEN_COLLECTION, _Worker
from beanie.exceptions import EmbeddingResumeLostError
from tests.support.database import init, require_replica_set
from tests.support.embedding import RecordingEmbedder

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]

EMBEDDER = RecordingEmbedder()


class FingerprintedEntry(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="resume_fingerprinted_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
                fingerprint="embedding_hash",
            )
        ]


class PlainEntry(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="resume_plain_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


class _SessionErrorWorker(_Worker):
    """Worker subclass whose first _session call fails with OperationFailure(code)."""

    def __init__(
        self, model: type[Document], code: int, calls: list[tuple[Any, bool]]
    ) -> None:
        super().__init__(model, _require_embedding_indexes(model), 10, 0.2, 3)
        self._error_code = code
        self._session_calls = calls

    async def _session(
        self, token: Any, started: asyncio.Event | None, scan: bool
    ) -> None:
        await asyncio.sleep(0)
        self._session_calls.append((token, scan))
        if len(self._session_calls) == 1:
            raise OperationFailure("boom", self._error_code)


async def _seed_token(db: Any, model: type[Document]) -> str:
    token_id = model.get_pymongo_collection().name
    await db.database[TOKEN_COLLECTION].insert_one(
        {"_id": token_id, "token": {"_data": "00"}}
    )
    return token_id


async def test_new_token_is_written_and_remembered() -> None:
    async with init(FingerprintedEntry, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _Worker(
            FingerprintedEntry,
            _require_embedding_indexes(FingerprintedEntry),
            10,
            0.1,
            0,
        )
        await worker.acquire_lease()
        try:
            await worker.save_token({"_data": "one"})
            stored = (
                await db.database[TOKEN_COLLECTION]
                .find({"_id": worker.token_id})
                .to_list()
            )
            assert [row["token"] for row in stored] == [{"_data": "one"}]
            assert worker.saved_token == {"_data": "one"}
        finally:
            await worker.release_lease()


async def test_already_saved_token_is_not_rewritten() -> None:
    async with init(FingerprintedEntry, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        worker = _Worker(
            FingerprintedEntry,
            _require_embedding_indexes(FingerprintedEntry),
            10,
            0.1,
            0,
        )
        await worker.acquire_lease()
        try:
            await worker.save_token({"_data": "one"})
            first = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": worker.token_id}
            )
            assert first is not None
            await asyncio.sleep(0.05)
            await worker.save_token({"_data": "one"})
            again = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": worker.token_id}
            )
            assert again is not None
            assert again["updated_at"] == first["updated_at"]

            await worker.save_token({"_data": "two"})
            updated = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": worker.token_id}
            )
            assert updated is not None
            assert updated["token"] == {"_data": "two"}
        finally:
            await worker.release_lease()


@pytest.mark.parametrize("model", [FingerprintedEntry, PlainEntry])
@pytest.mark.parametrize("code", [13, 10107, 9001, 2])
async def test_unrelated_operation_failure_keeps_token_and_reraises(
    model: type[Document], code: int
) -> None:
    async with init(
        FingerprintedEntry, PlainEntry, skip_search_indexes=True
    ) as db:
        await require_replica_set(db.client)
        token_id = await _seed_token(db, model)
        calls: list[tuple[Any, bool]] = []
        worker = _SessionErrorWorker(model, code, calls)

        with pytest.raises(OperationFailure) as raised:
            await worker.run(None)

        assert raised.value.code == code
        assert len(calls) == 1
        assert (
            await db.database[TOKEN_COLLECTION].count_documents(
                {"_id": token_id}
            )
            == 1
        )


@pytest.mark.parametrize("code", [286, 280, 136])
async def test_lost_position_error_deletes_token_and_scans(code: int) -> None:
    async with init(FingerprintedEntry, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        token_id = await _seed_token(db, FingerprintedEntry)
        calls: list[tuple[Any, bool]] = []
        worker = _SessionErrorWorker(FingerprintedEntry, code, calls)

        await worker.run(None)

        assert calls == [({"_data": "00"}, False), (None, True)]
        assert (
            await db.database[TOKEN_COLLECTION].count_documents(
                {"_id": token_id}
            )
            == 0
        )


@pytest.mark.parametrize("code", [286, 280, 136])
async def test_lost_position_without_fingerprint_stops_and_keeps_token(
    code: int,
) -> None:
    async with init(PlainEntry, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        token_id = await _seed_token(db, PlainEntry)
        calls: list[tuple[Any, bool]] = []
        worker = _SessionErrorWorker(PlainEntry, code, calls)

        with pytest.raises(EmbeddingResumeLostError) as caught:
            await worker.run(None)

        assert "reembed()" in str(caught.value)
        assert caught.value.beanie_hint
        assert (
            await db.database[TOKEN_COLLECTION].count_documents(
                {"_id": token_id}
            )
            == 1
        )

"""Embedding worker clearing behavior when an embedded source text becomes empty."""

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest

from beanie import Document
from beanie._odm.embedding import (
    _require_embedding_indexes,
    source_fingerprint,
)
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import TOKEN_COLLECTION, _Worker
from tests.support.database import init, require_replica_set
from tests.support.embedding import (
    RecordingEmbedder,
    RunningWorker,
    wait_until,
)

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]

EMBEDDER = RecordingEmbedder()
VEC = [1.0, 2.0, 3.0]
KEY = (1, "cleared_index")
WITH_VECTOR = {"embedding": VEC, "embedding_hash": "abc"}


def _index(**extra: Any) -> VectorIndex:
    return VectorIndex(
        name="cleared_index",
        path="embedding",
        dimensions=3,
        similarity="cosine",
        source="description",
        embedder=EMBEDDER,
        on_overflow="truncate",
        **extra,
    )


class HashedNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        auto_embed = False
        search_indexes = [_index(fingerprint="embedding_hash")]


class PlainNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [_index()]


def _worker(model: type[Document]) -> _Worker:
    return _Worker(model, _require_embedding_indexes(model), 10, 0.1, 0)


def _insert(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "operationType": "insert",
        "documentKey": {"_id": 1},
        "fullDocument": {"_id": 1, **document},
    }


def _update(
    document: dict[str, Any],
    updated: Sequence[str],
    removed: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "operationType": "update",
        "documentKey": {"_id": 1},
        "fullDocument": {"_id": 1, **document},
        "updateDescription": {
            "updatedFields": {name: 1 for name in updated},
            "removedFields": list(removed),
        },
    }


async def _raw(model: type[Document], doc_id: Any) -> dict[str, Any]:
    row = await model.get_pymongo_collection().find_one({"_id": doc_id})
    assert row is not None
    return row


# ----------------------------------------------------------- event queuing


async def test_update_that_empties_text_queues_clear() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        worker.add(
            _update({"description": "", **WITH_VECTOR}, ["description"])
        )
        assert KEY in worker.clearing
        assert worker.pending == {}


async def test_removing_text_field_queues_clear() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        worker.add(_update(WITH_VECTOR, [], removed=["description"]))
        assert KEY in worker.clearing


async def test_blank_text_counts_as_empty() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        worker.add(
            _update({"description": "  ", **WITH_VECTOR}, ["description"])
        )
        assert KEY in worker.clearing


async def test_update_that_also_writes_vector_keeps_it() -> None:
    async with init(PlainNote, skip_search_indexes=True):
        worker = _worker(PlainNote)
        worker.add(
            _update(
                {"description": "", "embedding": VEC},
                ["description", "embedding"],
            )
        )
        assert worker.clearing == {}


async def test_row_empty_from_start_is_not_queued() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        worker.add(_insert({"description": ""}))
        worker.add(_update({"description": ""}, ["description"]))
        assert worker.clearing == {}


async def test_change_of_another_field_does_not_clear() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        worker.add(_update({"description": "", **WITH_VECTOR}, ["other"]))
        assert worker.clearing == {}


async def test_insert_with_fingerprint_and_no_text_queues_clear() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        worker.add(_insert({"description": "", **WITH_VECTOR}))
        assert KEY in worker.clearing


async def test_insert_without_fingerprint_has_no_baseline_and_is_left_alone() -> (
    None
):
    async with init(PlainNote, skip_search_indexes=True):
        worker = _worker(PlainNote)
        worker.add(_insert({"description": "", "embedding": VEC}))
        assert worker.clearing == {}


async def test_newest_change_of_document_wins() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        worker.add(
            _update({"description": "", **WITH_VECTOR}, ["description"])
        )
        worker.add(
            _update({"description": "back", **WITH_VECTOR}, ["description"])
        )
        assert KEY not in worker.clearing
        assert KEY in worker.pending
        worker.add(
            _update({"description": "", **WITH_VECTOR}, ["description"])
        )
        assert KEY in worker.clearing
        assert KEY not in worker.pending


async def test_queued_clear_makes_worker_due() -> None:
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        assert not worker.due()
        worker.add(
            _update({"description": "", **WITH_VECTOR}, ["description"])
        )
        worker.pending_since -= 100
        assert worker.due()


async def test_text_change_with_current_fingerprint_is_neither_embedded_nor_cleared() -> (
    None
):
    async with init(HashedNote, skip_search_indexes=True):
        worker = _worker(HashedNote)
        current = source_fingerprint("hello", "truncate")
        worker.add(
            _update(
                {
                    "description": "hello",
                    "embedding": VEC,
                    "embedding_hash": current,
                },
                ["description"],
            )
        )
        assert worker.clearing == {}
        assert worker.pending == {}


# --------------------------------------------------- real replica-set flows


async def test_external_update_that_empties_text_clears_row() -> None:
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = HashedNote.get_pymongo_collection()
        inserted = await collection.insert_one(
            {"description": "hello", "embedding": VEC, "embedding_hash": "abc"}
        )
        async with RunningWorker(HashedNote):
            await collection.update_one(
                {"_id": inserted.inserted_id}, {"$set": {"description": ""}}
            )

            async def done() -> bool:
                row = await _raw(HashedNote, inserted.inserted_id)
                return (
                    row["embedding"] is None and row["embedding_hash"] is None
                )

            await wait_until(done)
        assert EMBEDDER.calls == []


async def test_external_replace_that_empties_text_clears_row_with_fingerprint() -> (
    None
):
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = HashedNote.get_pymongo_collection()
        inserted = await collection.insert_one(
            {"description": "hello", "embedding": VEC, "embedding_hash": "abc"}
        )
        async with RunningWorker(HashedNote):
            await collection.replace_one(
                {"_id": inserted.inserted_id},
                {"description": "", "embedding": VEC, "embedding_hash": "abc"},
            )

            async def done() -> bool:
                row = await _raw(HashedNote, inserted.inserted_id)
                return (
                    row["embedding"] is None and row["embedding_hash"] is None
                )

            await wait_until(done)
        assert EMBEDDER.calls == []


async def test_row_empty_from_start_is_left_untouched() -> None:
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = HashedNote.get_pymongo_collection()
        empty = await collection.insert_one({"description": ""})
        async with RunningWorker(HashedNote):
            marker = await collection.insert_one({"description": "marker"})

            async def done() -> bool:
                return (await _raw(HashedNote, marker.inserted_id)).get(
                    "embedding"
                ) is not None

            await wait_until(done)
        row = await _raw(HashedNote, empty.inserted_id)
        assert "embedding" not in row
        assert "embedding_hash" not in row


async def test_text_written_again_before_flush_is_embedded_not_cleared() -> (
    None
):
    EMBEDDER.reset()
    async with init(PlainNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = PlainNote.get_pymongo_collection()
        inserted = await collection.insert_one(
            {"description": "hello", "embedding": VEC}
        )
        async with RunningWorker(PlainNote, max_wait=0.5):
            await collection.update_one(
                {"_id": inserted.inserted_id}, {"$set": {"description": ""}}
            )
            await collection.update_one(
                {"_id": inserted.inserted_id}, {"$set": {"description": "bye"}}
            )

            async def done() -> bool:
                row = await _raw(PlainNote, inserted.inserted_id)
                return row["embedding"] == [3.0, float(ord("b")), 0.0]

            await wait_until(done)


async def test_token_is_not_saved_while_clear_waits() -> None:
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = HashedNote.get_pymongo_collection()
        inserted = await collection.insert_one(
            {"description": "hello", "embedding": VEC, "embedding_hash": "abc"}
        )
        # Long max_wait keeps the clear queued without flushing.
        async with RunningWorker(HashedNote, max_wait=10.0):
            initial = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": collection.name}
            )
            assert initial is not None
            await collection.update_one(
                {"_id": inserted.inserted_id}, {"$set": {"description": ""}}
            )
            await asyncio.sleep(0.5)
            during = await db.database[TOKEN_COLLECTION].find_one(
                {"_id": collection.name}
            )
            assert during is not None
            assert during["token"] == initial["token"]
            assert (await _raw(HashedNote, inserted.inserted_id))[
                "embedding"
            ] == VEC

        # Restarting replays the un-flushed event from the saved token and clears it.
        async with RunningWorker(HashedNote, max_wait=0.1):

            async def cleared() -> bool:
                row = await _raw(HashedNote, inserted.inserted_id)
                return (
                    row["embedding"] is None and row["embedding_hash"] is None
                )

            await wait_until(cleared)


async def test_clear_does_not_overwrite_text_written_after_event() -> None:
    async with init(HashedNote, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = HashedNote.get_pymongo_collection()
        inserted = await collection.insert_one(
            {"description": "newer", "embedding": VEC, "embedding_hash": "abc"}
        )
        worker = _worker(HashedNote)
        await worker.acquire_lease()
        try:
            worker.clearing[inserted.inserted_id, "cleared_index"] = (
                "",
                worker.indexes[0],
            )
            await worker._flush_clears()
        finally:
            await worker.release_lease()
        row = await _raw(HashedNote, inserted.inserted_id)
        assert row["embedding"] == VEC
        assert row["embedding_hash"] == "abc"

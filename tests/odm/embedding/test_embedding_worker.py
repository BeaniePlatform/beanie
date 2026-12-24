"""Embedding worker end-to-end behavior: change-stream follow, stale detection, guarded writes, and resume."""

import asyncio
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from beanie import Document
from beanie._odm.embedding import source_fingerprint
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import TOKEN_COLLECTION, run_embedding_worker
from beanie.exceptions import (
    EmbeddingResumeLostError,
    StaleEmbeddingWarning,
    UsageError,
)
from beanie.operators import Set
from tests.support.database import (
    init,
    init_on,
    require_replica_set,
    server_dsn,
    unique_database_name,
)
from tests.support.embedding import (
    RecordingEmbedder,
    RunningWorker,
    wait_until,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]

EMBEDDER = RecordingEmbedder()


class CatalogItem(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        search_indexes = [
            VectorIndex(
                name="catalog_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
                fingerprint="embedding_hash",
            )
        ]


class PlainCatalogItem(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="plain_catalog_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


class UnindexedItem(Document):
    description: str | None = None


async def _vector_of(model: type[Any], doc_id: Any) -> list[float] | None:
    raw = await model.get_pymongo_collection().find_one({"_id": doc_id})
    return raw.get("embedding") if raw else None


async def test_insert_without_vector_gets_embedded() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        async with RunningWorker(CatalogItem):
            result = await CatalogItem.get_pymongo_collection().insert_one(
                {"description": "hello"}
            )

            async def done() -> bool:
                return (
                    await _vector_of(CatalogItem, result.inserted_id)
                    is not None
                )

            await wait_until(done)

        raw = await CatalogItem.get_pymongo_collection().find_one(
            {"_id": result.inserted_id}
        )
        assert raw is not None
        assert raw["embedding"] == [5.0, float(ord("h")), 0.0]
        assert raw["embedding_hash"] == source_fingerprint("hello", "truncate")


async def test_operator_update_reembeds() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        doc = await CatalogItem(description="hello").insert()
        EMBEDDER.reset()
        async with RunningWorker(CatalogItem):
            with pytest.warns(StaleEmbeddingWarning):
                await CatalogItem.find_one(CatalogItem.id == doc.id).update(
                    Set({CatalogItem.description: "hello world"})
                )

            async def done() -> bool:
                vector = await _vector_of(CatalogItem, doc.id)
                return vector == [11.0, float(ord("h")), 0.0]

            await wait_until(done)


async def test_external_write_reembeds() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        doc = await CatalogItem(description="hello").insert()
        async with RunningWorker(CatalogItem):
            await CatalogItem.get_pymongo_collection().update_one(
                {"_id": doc.id}, {"$set": {"description": "bye"}}
            )

            async def done() -> bool:
                vector = await _vector_of(CatalogItem, doc.id)
                return vector == [3.0, float(ord("b")), 0.0]

            await wait_until(done)


async def test_worker_own_write_does_not_loop() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        doc = await CatalogItem(description="hello").insert()
        EMBEDDER.reset()
        async with RunningWorker(CatalogItem):
            await CatalogItem.get_pymongo_collection().update_one(
                {"_id": doc.id}, {"$set": {"description": "again"}}
            )

            async def done() -> bool:
                return await _vector_of(CatalogItem, doc.id) == [
                    5.0,
                    float(ord("a")),
                    0.0,
                ]

            await wait_until(done)
            await asyncio.sleep(0.5)

        assert len(EMBEDDER.calls) == 1


async def test_concurrent_changes_use_single_provider_call() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        docs = [
            await CatalogItem(description=f"text {i}").insert()
            for i in range(4)
        ]
        EMBEDDER.reset()
        async with RunningWorker(CatalogItem, max_wait=1.0):
            collection = CatalogItem.get_pymongo_collection()
            for doc in docs:
                await collection.update_one(
                    {"_id": doc.id}, {"$set": {"description": "changed"}}
                )

            async def done() -> bool:
                vectors = [
                    await _vector_of(CatalogItem, doc.id) for doc in docs
                ]
                return all(v == [7.0, float(ord("c")), 0.0] for v in vectors)

            await wait_until(done)

        assert len(EMBEDDER.calls) == 1
        assert len(EMBEDDER.calls[0][1]) == 4


async def test_text_changed_twice_keeps_newer_vector() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        doc = await CatalogItem(description="hello").insert()
        async with RunningWorker(CatalogItem, max_wait=1.0):
            collection = CatalogItem.get_pymongo_collection()
            await collection.update_one(
                {"_id": doc.id}, {"$set": {"description": "first"}}
            )
            await collection.update_one(
                {"_id": doc.id}, {"$set": {"description": "second one"}}
            )

            async def done() -> bool:
                return await _vector_of(CatalogItem, doc.id) == [
                    10.0,
                    float(ord("s")),
                    0.0,
                ]

            await wait_until(done)
            await asyncio.sleep(0.3)

        assert await _vector_of(CatalogItem, doc.id) == [
            10.0,
            float(ord("s")),
            0.0,
        ]


async def test_vector_written_with_text_is_left_alone() -> None:
    EMBEDDER.reset()
    async with init(PlainCatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        doc = await PlainCatalogItem(
            description="hello", embedding=[9.0, 9.0, 9.0]
        ).insert()
        EMBEDDER.reset()
        async with RunningWorker(PlainCatalogItem):
            await PlainCatalogItem.get_pymongo_collection().update_one(
                {"_id": doc.id},
                {"$set": {"description": "new", "embedding": [8.0, 8.0, 8.0]}},
            )
            await asyncio.sleep(0.6)

        assert EMBEDDER.calls == []
        assert await _vector_of(PlainCatalogItem, doc.id) == [8.0, 8.0, 8.0]


async def test_without_fingerprint_text_only_change_reembeds() -> None:
    EMBEDDER.reset()
    async with init(PlainCatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        doc = await PlainCatalogItem(description="hello").insert()
        async with RunningWorker(PlainCatalogItem):
            await PlainCatalogItem.get_pymongo_collection().update_one(
                {"_id": doc.id}, {"$set": {"description": "bye"}}
            )

            async def done() -> bool:
                return await _vector_of(PlainCatalogItem, doc.id) == [
                    3.0,
                    float(ord("b")),
                    0.0,
                ]

            await wait_until(done)


async def test_restart_continues_from_saved_token() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = CatalogItem.get_pymongo_collection()
        doc = await CatalogItem(description="hello").insert()
        async with RunningWorker(CatalogItem):
            await collection.update_one(
                {"_id": doc.id}, {"$set": {"description": "one"}}
            )

            async def first_done() -> bool:
                return await _vector_of(CatalogItem, doc.id) == [
                    3.0,
                    float(ord("o")),
                    0.0,
                ]

            await wait_until(first_done)

            async def token_saved() -> bool:
                return (
                    await db.database[TOKEN_COLLECTION].count_documents(
                        {"_id": collection.name}
                    )
                    == 1
                )

            await wait_until(token_saved)

        # Worker is stopped: this change must be picked up on restart.
        await collection.update_one(
            {"_id": doc.id}, {"$set": {"description": "two words"}}
        )
        async with RunningWorker(CatalogItem):

            async def second_done() -> bool:
                return await _vector_of(CatalogItem, doc.id) == [
                    9.0,
                    float(ord("t")),
                    0.0,
                ]

            await wait_until(second_done)


async def test_lost_token_falls_back_to_scan_with_fingerprint() -> None:
    EMBEDDER.reset()
    app_name = unique_app_name()
    db_name = unique_database_name("lost_token_scan")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        try:
            await require_replica_set(client)
            database = client[db_name]
            await init_on(database, CatalogItem, skip_search_indexes=True)
            collection = CatalogItem.get_pymongo_collection()
            doc = await CatalogItem(description="hello").insert()
            await database[TOKEN_COLLECTION].insert_one(
                {"_id": collection.name, "token": {"_data": "stale-token"}}
            )
            await collection.update_one(
                {"_id": doc.id}, {"$set": {"description": "changed"}}
            )
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["aggregate"], "errorCode": 286},
            ), RunningWorker(CatalogItem):

                async def done() -> bool:
                    return await _vector_of(CatalogItem, doc.id) == [
                        7.0,
                        float(ord("c")),
                        0.0,
                    ]

                await wait_until(done)
        finally:
            await client.drop_database(db_name)


async def test_lost_token_without_fingerprint_stops_worker() -> None:
    EMBEDDER.reset()
    app_name = unique_app_name()
    db_name = unique_database_name("lost_token_stop")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        try:
            await require_replica_set(client)
            database = client[db_name]
            await init_on(database, PlainCatalogItem, skip_search_indexes=True)
            collection = PlainCatalogItem.get_pymongo_collection()
            await database[TOKEN_COLLECTION].insert_one(
                {"_id": collection.name, "token": {"_data": "stale-token"}}
            )
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["aggregate"], "errorCode": 286},
            ):
                with pytest.raises(EmbeddingResumeLostError) as caught:
                    await run_embedding_worker(PlainCatalogItem)
            assert "reembed()" in str(caught.value)
            assert caught.value.beanie_hint
        finally:
            await client.drop_database(db_name)


async def test_model_without_embedding_index_is_refused() -> None:
    async with init(UnindexedItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        with pytest.raises(UsageError, match="embedder") as caught:
            await run_embedding_worker(UnindexedItem)
        assert caught.value.beanie_hint


async def test_reembed_stale_embeds_only_changed_documents() -> None:
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        fresh = await CatalogItem(description="fresh").insert()
        stale = await CatalogItem(description="stale").insert()
        await CatalogItem.get_pymongo_collection().update_one(
            {"_id": stale.id}, {"$set": {"description": "changed text"}}
        )
        EMBEDDER.reset()

        assert await CatalogItem.reembed_stale() == 1
        assert await _vector_of(CatalogItem, fresh.id) is not None
        assert await _vector_of(CatalogItem, stale.id) == [
            12.0,
            float(ord("c")),
            0.0,
        ]
        assert EMBEDDER.calls[0][1] == ["changed text"]


async def test_reembed_stale_requires_fingerprint() -> None:
    async with init(PlainCatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        with pytest.raises(UsageError, match="fingerprint") as caught:
            await PlainCatalogItem.reembed_stale()
        assert caught.value.beanie_hint


async def test_malformed_token_raises_operation_failure_and_keeps_token() -> (
    None
):
    EMBEDDER.reset()
    async with init(CatalogItem, skip_search_indexes=True) as db:
        await require_replica_set(db.client)
        collection = CatalogItem.get_pymongo_collection()
        await db.database[TOKEN_COLLECTION].insert_one(
            {"_id": collection.name, "token": {"_data": "00"}}
        )
        with pytest.raises(OperationFailure):
            await run_embedding_worker(CatalogItem)
        assert (
            await db.database[TOKEN_COLLECTION].count_documents(
                {"_id": collection.name}
            )
            == 1
        )

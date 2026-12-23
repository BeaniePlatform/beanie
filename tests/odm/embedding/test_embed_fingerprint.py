"""Embedding source_fingerprint, stale detection without state management, and backfill."""

import warnings
from typing import Any

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie._odm.embedding import source_fingerprint
from beanie._odm.fields import VectorIndex
from beanie.exceptions import SearchDefinitionError, StaleEmbeddingWarning
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


def _index(**overrides: Any) -> VectorIndex:
    options: dict[str, Any] = {
        "name": "fp_index",
        "path": "embedding",
        "dimensions": 3,
        "similarity": "cosine",
        "source": "description",
        "embedder": EMBEDDER,
        "on_overflow": "truncate",
        "fingerprint": "embedding_hash",
    }
    options.update(overrides)
    return VectorIndex(**options)


class FingerprintedNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        search_indexes = [_index()]


class TrackedFingerprintedNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        use_state_management = True
        search_indexes = [_index()]


class StrictFingerprintedNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        search_indexes = [_index(on_overflow="error")]


def test_source_fingerprint_is_16_hex_chars_and_tracks_text() -> None:
    first = source_fingerprint("hello", "truncate")

    assert len(first) == 16
    int(first, 16)
    assert first == source_fingerprint("hello", "truncate")
    assert first != source_fingerprint("hello!", "truncate")


def test_source_fingerprint_tracks_on_overflow() -> None:
    assert source_fingerprint("hello", "truncate") != source_fingerprint(
        "hello", "error"
    )


def test_fingerprint_option_requires_source() -> None:
    with pytest.raises(
        ValidationError, match="VectorIndex fingerprint needs a source"
    ):
        VectorIndex(
            name="missing_source",
            path="embedding",
            dimensions=3,
            similarity="cosine",
            fingerprint="embedding_hash",
        )


async def test_insert_writes_fingerprint_beside_vector() -> None:
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        doc = await FingerprintedNote(description="hello").insert()

        stored = await FingerprintedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding_hash == source_fingerprint("hello", "truncate")
        assert stored.embedding == [5.0, float(ord("h")), 0.0]


async def test_save_without_state_management_re_embeds_changed_text() -> None:
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        doc = await FingerprintedNote(description="hello").insert()
        EMBEDDER.calls.clear()

        doc.description = "hello world"
        await doc.save()

        assert len(EMBEDDER.calls) == 1
        stored = await FingerprintedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [11.0, float(ord("h")), 0.0]
        assert stored.embedding_hash == source_fingerprint(
            "hello world", "truncate"
        )


async def test_save_with_unchanged_text_does_not_re_embed() -> None:
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        doc = await FingerprintedNote(description="hello").insert()
        EMBEDDER.calls.clear()

        await doc.save()

        assert EMBEDDER.calls == []


async def test_freshly_loaded_document_uses_stored_hash_for_staleness() -> (
    None
):
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        doc = await FingerprintedNote(description="hello").insert()
        EMBEDDER.calls.clear()

        loaded = await FingerprintedNote.get(doc.id)
        assert loaded is not None
        loaded.description = "other text"
        await loaded.save()

        assert len(EMBEDDER.calls) == 1


async def test_pre_fingerprint_document_keeps_vector_and_backfills_hash() -> (
    None
):
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        await FingerprintedNote.get_pymongo_collection().insert_one(
            {"description": "hello", "embedding": [9.0, 9.0, 9.0]}
        )
        doc = await FingerprintedNote.find_one(
            FingerprintedNote.description == "hello"
        )
        assert doc is not None

        await doc.save()

        assert EMBEDDER.calls == []
        stored = await FingerprintedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [9.0, 9.0, 9.0]
        assert stored.embedding_hash == source_fingerprint("hello", "truncate")


async def test_missing_vector_is_embedded_even_when_hash_matches() -> None:
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        doc = await FingerprintedNote(
            description="hello",
            embedding_hash=source_fingerprint("hello", "truncate"),
        ).insert()

        assert doc.embedding == [5.0, float(ord("h")), 0.0]
        assert len(EMBEDDER.calls) == 1


async def test_with_state_management_hash_tracks_changed_text() -> None:
    EMBEDDER.reset()
    async with init(TrackedFingerprintedNote, skip_search_indexes=True):
        doc = await TrackedFingerprintedNote(description="hello").insert()
        EMBEDDER.calls.clear()

        doc.description = "hello again"
        await doc.save()

        assert len(EMBEDDER.calls) == 1
        stored = await TrackedFingerprintedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding_hash == source_fingerprint(
            "hello again", "truncate"
        )


async def test_no_stale_warning_without_state_management_when_fingerprinted() -> (
    None
):
    with warnings.catch_warnings():
        warnings.simplefilter("error", StaleEmbeddingWarning)
        async with init(FingerprintedNote, skip_search_indexes=True):
            pass


async def test_manual_embed_refreshes_fingerprint() -> None:
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        doc = await FingerprintedNote(description="hello").insert()
        doc.embedding_hash = "stale"

        await doc.embed()

        assert doc.embedding_hash == source_fingerprint("hello", "truncate")


async def test_reembed_writes_fingerprint() -> None:
    EMBEDDER.reset()
    async with init(FingerprintedNote, skip_search_indexes=True):
        doc = await FingerprintedNote(description="hello").insert()
        await FingerprintedNote.get_pymongo_collection().update_one(
            {"_id": doc.id}, {"$set": {"embedding_hash": "stale"}}
        )

        assert await FingerprintedNote.reembed() == 1

        stored = await FingerprintedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding_hash == source_fingerprint("hello", "truncate")


async def test_stored_hash_follows_on_overflow_setting() -> None:
    EMBEDDER.reset()
    async with init(StrictFingerprintedNote, skip_search_indexes=True):
        doc = await StrictFingerprintedNote(description="hello").insert()

        assert doc.embedding_hash == source_fingerprint("hello", "error")


async def test_missing_fingerprint_field_on_model_fails_at_init() -> None:
    class BrokenFingerprintNote(Document):
        description: str | None = None
        embedding: list[float] | None = None

        class Settings:
            search_indexes = [_index(fingerprint="missing_hash")]

    with pytest.raises(SearchDefinitionError, match="fingerprint") as caught:
        async with init(BrokenFingerprintNote, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Start the path with the name of a field of the model."
    )


async def test_pre_fingerprint_row_re_embeds_when_text_changed_in_save() -> (
    None
):
    EMBEDDER.reset()
    async with init(TrackedFingerprintedNote, skip_search_indexes=True):
        await TrackedFingerprintedNote.get_pymongo_collection().insert_one(
            {"description": "hello", "embedding": [9.0, 9.0, 9.0]}
        )
        doc = await TrackedFingerprintedNote.find_one(
            TrackedFingerprintedNote.description == "hello"
        )
        assert doc is not None

        doc.description = "something new"
        await doc.save()

        assert len(EMBEDDER.calls) == 1
        stored = await TrackedFingerprintedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [13.0, float(ord("s")), 0.0]
        assert stored.embedding_hash == source_fingerprint(
            "something new", "truncate"
        )


async def test_pre_fingerprint_row_with_unchanged_text_keeps_vector() -> None:
    EMBEDDER.reset()
    async with init(TrackedFingerprintedNote, skip_search_indexes=True):
        await TrackedFingerprintedNote.get_pymongo_collection().insert_one(
            {"description": "hello", "embedding": [9.0, 9.0, 9.0]}
        )
        doc = await TrackedFingerprintedNote.find_one(
            TrackedFingerprintedNote.description == "hello"
        )
        assert doc is not None

        await doc.save()

        assert EMBEDDER.calls == []
        stored = await TrackedFingerprintedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [9.0, 9.0, 9.0]
        assert stored.embedding_hash == source_fingerprint("hello", "truncate")

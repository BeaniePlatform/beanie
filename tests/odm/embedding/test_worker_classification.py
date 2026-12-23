"""Unit tests for embedding worker error classification, path overlap, stale detection, and dimension checks."""

from collections.abc import Sequence
from typing import Any

import httpx2
import pytest
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError

from beanie import Document
from beanie._odm.embedding import (
    _require_embedding_indexes,
    source_fingerprint,
)
from beanie._odm.fields import VectorIndex
from beanie.embedding_worker import (
    TOKEN_COLLECTION,
    _is_text_refusal,
    _is_transient,
    _touches,
    _Worker,
)
from beanie.exceptions import EmbeddingDimensionError, UsageError
from tests.support.database import init
from tests.support.embedding import EmbedResult, RecordingEmbedder

pytestmark = pytest.mark.unit

EMBEDDER = RecordingEmbedder()


class ShortEmbedder:
    """Protocol embedder returning only one vector regardless of batch size."""

    dimensions = 3

    async def embed_documents(
        self,
        documents: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        return EmbedResult([[1.0, 2.0, 3.0]])

    async def embed_query(
        self,
        query: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        return EmbedResult([[1.0, 2.0, 3.0]])


class WrongSizeEmbedder:
    """Protocol embedder returning 2-element vectors for a 3-dimension index."""

    dimensions = 3

    async def embed_documents(
        self,
        documents: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        texts = [documents] if isinstance(documents, str) else list(documents)
        return EmbedResult([[1.0, 2.0] for _ in texts])

    async def embed_query(
        self,
        query: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        return EmbedResult([[1.0, 2.0]])


class TrackedNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="tracked_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
                fingerprint="embedding_hash",
            )
        ]


class PlainNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="plain_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=EMBEDDER,
                on_overflow="truncate",
            )
        ]


class ShortVectorNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="short_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=ShortEmbedder(),
                on_overflow="truncate",
            )
        ]


class WrongSizeNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            VectorIndex(
                name="wrong_size_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="description",
                embedder=WrongSizeEmbedder(),
                on_overflow="truncate",
            )
        ]


def _worker(model: type[Document], retries: int = 0) -> _Worker:
    return _Worker(model, _require_embedding_indexes(model), 10, 0.1, retries)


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


def _http(status: int) -> ModelHTTPError:
    return ModelHTTPError(status_code=status, model_name="m", body=None)


# ------------------------------------------------------ _is_transient


@pytest.mark.parametrize(
    "error",
    [
        OSError("network down"),
        ConnectionResetError("reset"),
        TimeoutError("slow"),
        httpx2.ConnectError("no route"),
        httpx2.ReadTimeout("slow"),
        ModelAPIError(model_name="m", message="connection failed"),
        _http(408),
        _http(409),
        _http(429),
        _http(500),
        _http(503),
    ],
    ids=repr,
)
def test_transient_errors_classify_as_transient(error: Exception) -> None:
    assert _is_transient(error) is True


@pytest.mark.parametrize(
    "error",
    [
        TypeError("bug"),
        AttributeError("bug"),
        KeyError("bug"),
        ValueError("bad text"),
        EmbeddingDimensionError("wrong size", hint="check dimensions"),
        _http(400),
        _http(401),
        _http(403),
        _http(404),
        _http(413),
        _http(422),
    ],
    ids=repr,
)
def test_permanent_errors_do_not_classify_as_transient(
    error: Exception,
) -> None:
    assert _is_transient(error) is False


# --------------------------------------------------- _is_text_refusal


@pytest.mark.parametrize(
    "error",
    [
        ValueError("text too long"),
        _http(400),
        _http(413),
        _http(422),
    ],
    ids=repr,
)
def test_text_refusal_errors_classify_as_refusal(error: Exception) -> None:
    assert _is_text_refusal(error) is True


@pytest.mark.parametrize(
    "error",
    [
        UsageError("bad option", hint="fix it"),
        EmbeddingDimensionError("wrong size", hint="check dimensions"),
        OSError("network down"),
        TypeError("bug"),
        _http(401),
        _http(403),
        _http(404),
        _http(429),
        _http(500),
    ],
    ids=repr,
)
def test_non_text_errors_do_not_classify_as_refusal(error: Exception) -> None:
    assert _is_text_refusal(error) is False


# ----------------------------------------------------------- _touches


@pytest.mark.parametrize(
    "changed, key, expected",
    [
        (["description"], "description", True),
        (["meta.title"], "meta", True),
        (["meta"], "meta.title", True),
        (["meta_other"], "meta", False),
        (["other", "meta.body"], "meta.title", False),
        ([], "description", False),
    ],
)
def test_touches_matches_exact_parent_and_child_paths(
    changed: list[str], key: str, expected: bool
) -> None:
    assert _touches(changed, key) is expected


def test_source_of_returns_source_and_refuses_missing_source() -> None:
    from beanie._odm.embedding import source_of
    from beanie.exceptions import StateError

    with_source = VectorIndex(
        name="with_src",
        path="embedding",
        dimensions=3,
        similarity="cosine",
        source="description",
        embedder=EMBEDDER,
        on_overflow="truncate",
    )
    assert source_of(with_source) == "description"

    without_source = VectorIndex(
        name="no_src",
        path="embedding",
        dimensions=3,
        similarity="cosine",
    )
    with pytest.raises(StateError, match="no_src") as caught:
        source_of(without_source)
    assert caught.value.beanie_hint


# ------------------------------------------------------------- _stale


async def test_change_without_full_document_is_not_stale() -> None:
    async with init(TrackedNote, skip_search_indexes=True):
        event = {"operationType": "delete", "documentKey": {"_id": 1}}
        unit = _worker(TrackedNote)
        assert unit._stale(unit.indexes[0], event) is None


async def test_update_of_another_field_is_not_stale() -> None:
    async with init(TrackedNote, skip_search_indexes=True):
        unit = _worker(TrackedNote)
        event = _update({"description": "a cat"}, ["other"])
        assert unit._stale(unit.indexes[0], event) is None


async def test_update_of_source_returns_its_text() -> None:
    async with init(PlainNote, skip_search_indexes=True):
        unit = _worker(PlainNote)
        event = _update(
            {"description": "a cat", "embedding": [1.0, 2.0, 3.0]},
            ["description"],
        )
        assert unit._stale(unit.indexes[0], event) == "a cat"


async def test_removed_source_field_counts_as_touched() -> None:
    async with init(PlainNote, skip_search_indexes=True):
        unit = _worker(PlainNote)
        event = _update({"description": "still here"}, [], ["description"])
        assert unit._stale(unit.indexes[0], event) == "still here"


@pytest.mark.parametrize("text", [None, "", "   ", 42])
async def test_source_without_nonempty_text_is_not_stale(text: Any) -> None:
    async with init(TrackedNote, skip_search_indexes=True):
        unit = _worker(TrackedNote)
        assert (
            unit._stale(unit.indexes[0], _insert({"description": text}))
            is None
        )


async def test_document_without_vector_is_stale() -> None:
    async with init(TrackedNote, skip_search_indexes=True):
        unit = _worker(TrackedNote)
        event = _insert({"description": "a cat"})
        assert unit._stale(unit.indexes[0], event) == "a cat"


async def test_with_fingerprint_changed_text_is_stale() -> None:
    async with init(TrackedNote, skip_search_indexes=True):
        unit = _worker(TrackedNote)
        index = unit.indexes[0]
        event = _insert(
            {
                "description": "a new text",
                "embedding": [1.0, 2.0, 3.0],
                "embedding_hash": source_fingerprint(
                    index.prepare_text("an old text"), index.on_overflow
                ),
            }
        )
        assert unit._stale(index, event) == "a new text"


async def test_with_fingerprint_unchanged_text_is_not_stale() -> None:
    async with init(TrackedNote, skip_search_indexes=True):
        unit = _worker(TrackedNote)
        index = unit.indexes[0]
        event = _insert(
            {
                "description": "the same",
                "embedding": [1.0, 2.0, 3.0],
                "embedding_hash": source_fingerprint(
                    index.prepare_text("the same"), index.on_overflow
                ),
            }
        )
        assert unit._stale(index, event) is None


async def test_without_fingerprint_update_of_vector_is_not_stale() -> None:
    async with init(PlainNote, skip_search_indexes=True):
        unit = _worker(PlainNote)
        event = _update(
            {"description": "a cat", "embedding": [1.0, 2.0, 3.0]},
            ["description", "embedding"],
        )
        assert unit._stale(unit.indexes[0], event) is None


async def test_without_fingerprint_insert_with_vector_is_not_stale() -> None:
    async with init(PlainNote, skip_search_indexes=True):
        unit = _worker(PlainNote)
        event = _insert({"description": "a cat", "embedding": [1.0, 2.0, 3.0]})
        assert unit._stale(unit.indexes[0], event) is None


# --------------------------------------------------------- save_token


async def test_save_token_none_writes_nothing() -> None:
    async with init(TrackedNote, skip_search_indexes=True) as db:
        unit = _worker(TrackedNote)
        await unit.save_token(None)
        stored = await db.database[TOKEN_COLLECTION].find().to_list()
        assert stored == []
        assert unit.saved_token is None


# -------------------------------------------------------------- flush


async def test_fewer_vectors_than_texts_is_refused_without_writing() -> None:
    async with init(ShortVectorNote, skip_search_indexes=True):
        first = await ShortVectorNote(description="one").insert()
        second = await ShortVectorNote(description="two").insert()
        unit = _worker(ShortVectorNote)
        await unit.acquire_lease()
        try:
            unit.pending[first.id, "short_index"] = ("one", unit.indexes[0])
            unit.pending[second.id, "short_index"] = ("two", unit.indexes[0])
            with pytest.raises(
                EmbeddingDimensionError, match="1 vectors for 2"
            ) as caught:
                await unit.flush()
            assert caught.value.beanie_hint
        finally:
            await unit.release_lease()
        stored = (
            await ShortVectorNote.get_pymongo_collection().find().to_list()
        )
        assert len(stored) == 2
        assert all(row["embedding"] is None for row in stored)


async def test_wrong_vector_size_is_refused_without_writing() -> None:
    async with init(WrongSizeNote, skip_search_indexes=True):
        doc = await WrongSizeNote(description="one").insert()
        unit = _worker(WrongSizeNote)
        await unit.acquire_lease()
        try:
            unit.pending[doc.id, "wrong_size_index"] = ("one", unit.indexes[0])
            with pytest.raises(
                EmbeddingDimensionError,
                match=r"2 dimensions.*'wrong_size_index'.*3",
            ) as caught:
                await unit.flush()
            assert caught.value.beanie_hint
        finally:
            await unit.release_lease()
        row = await WrongSizeNote.get_pymongo_collection().find_one(
            {"_id": doc.id}
        )
        assert row is not None
        assert row["embedding"] is None

"""Embedding overflow options: truncator, max_chars, on_overflow, and mandatory choice."""

from typing import Annotated, Any

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie._odm.embedding import source_fingerprint
from beanie._odm.fields import Embedded, Vector, VectorIndex
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


def _index(**overrides: Any) -> VectorIndex:
    options: dict[str, Any] = {
        "name": "overflow_index",
        "path": "embedding",
        "dimensions": 3,
        "similarity": "cosine",
        "source": "description",
        "embedder": EMBEDDER,
        "fingerprint": "embedding_hash",
    }
    options.update(overrides)
    return VectorIndex(**options)


class CutNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        search_indexes = [_index(max_chars=4)]


class TruncatingNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        search_indexes = [_index(on_overflow="truncate")]


class HashedCutNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        search_indexes = [_index(max_chars=5)]


class ReembedCutNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        search_indexes = [_index(max_chars=3)]


class EmbeddedNoChoiceNote(Document):
    description: Annotated[
        str | None,
        Embedded(embedder=EMBEDDER, dimensions=3, similarity="cosine"),
    ] = None


class VectorNoChoiceNote(Document):
    description: str | None = None
    embedding: Annotated[
        list[float] | None,
        Vector(
            dimensions=3,
            similarity="cosine",
            source="description",
            embedder=EMBEDDER,
        ),
    ] = None


class EmbeddedWithMaxCharsNote(Document):
    description: Annotated[
        str | None,
        Embedded(
            embedder=EMBEDDER, dimensions=3, similarity="cosine", max_chars=4
        ),
    ] = None


def test_index_with_embedder_requires_overflow_choice() -> None:
    with pytest.raises(ValidationError, match="on_overflow"):
        _index()


def test_any_single_overflow_choice_is_accepted() -> None:
    on_error = _index(on_overflow="error")
    assert on_error.on_overflow == "error"
    assert on_error.max_chars is None
    assert on_error.truncator is None

    by_chars = _index(max_chars=1000)
    assert by_chars.max_chars == 1000
    assert by_chars.on_overflow is None

    def cut_ten(text: str) -> str:
        return text[:10]

    by_truncator = _index(truncator=cut_ten)
    assert by_truncator.truncator is cut_ten
    assert by_truncator.on_overflow is None


def test_max_chars_zero_means_no_cutting_and_is_valid_choice() -> None:
    index = _index(max_chars=0)

    assert index.prepare_text("x" * 50) == "x" * 50
    assert index.provider_settings() is None


def test_index_without_embedder_needs_no_overflow_choice() -> None:
    index = VectorIndex(
        name="plain", path="embedding", dimensions=3, similarity="cosine"
    )
    assert index.name == "plain"
    assert index.path == "embedding"
    assert index.dimensions == 3
    assert index.similarity == "cosine"
    assert index.embedder is None
    assert index.on_overflow is None


def test_max_chars_cuts_text_by_character_count() -> None:
    assert _index(max_chars=4).prepare_text("hello world") == "hell"


def test_truncator_runs_before_max_chars() -> None:
    index = _index(truncator=lambda text: text.upper(), max_chars=3)

    assert index.prepare_text("hello") == "HEL"


def test_provider_settings_follow_on_overflow() -> None:
    assert _index(on_overflow="truncate").provider_settings() == {
        "truncate": True
    }
    assert _index(on_overflow="error").provider_settings() == {
        "truncate": False
    }


def test_negative_max_chars_is_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        _index(max_chars=-1)
    assert caught.value.errors()[0]["loc"] == ("max_chars",)
    assert caught.value.errors()[0]["type"] == "greater_than_equal"


async def test_embedder_receives_cut_text() -> None:
    EMBEDDER.reset()
    async with init(CutNote, skip_search_indexes=True):
        doc = await CutNote(description="hello world").insert()

        assert EMBEDDER.calls[0][1] == ["hell"]
        assert EMBEDDER.calls[0][2] is None
        assert doc.embedding == [4.0, float(ord("h")), 0.0]


async def test_provider_setting_is_sent_with_on_overflow() -> None:
    EMBEDDER.reset()
    async with init(TruncatingNote, skip_search_indexes=True):
        await TruncatingNote(description="hello").insert()

        assert EMBEDDER.calls[0][2] == {"truncate": True}


async def test_fingerprint_tracks_cut_text() -> None:
    EMBEDDER.reset()
    async with init(HashedCutNote, skip_search_indexes=True):
        doc = await HashedCutNote(description="hello world").insert()
        assert doc.embedding_hash == source_fingerprint("hello", "none")
        EMBEDDER.calls.clear()

        doc.description = "hello there"
        await doc.save()

        assert EMBEDDER.calls == []


async def test_reembed_sends_cut_text() -> None:
    EMBEDDER.reset()
    async with init(ReembedCutNote, skip_search_indexes=True):
        await ReembedCutNote(description="hello").insert()
        EMBEDDER.calls.clear()

        await ReembedCutNote.reembed()

        assert EMBEDDER.calls[0][1] == ["hel"]


async def test_embedded_and_vector_annotations_require_overflow_choice() -> (
    None
):
    with pytest.raises(ValidationError, match="on_overflow"):
        async with init(EmbeddedNoChoiceNote, skip_search_indexes=True):
            pass
    with pytest.raises(ValidationError, match="on_overflow"):
        async with init(VectorNoChoiceNote, skip_search_indexes=True):
            pass


async def test_embedded_annotation_passes_max_chars_through() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedWithMaxCharsNote, skip_search_indexes=True):
        await EmbeddedWithMaxCharsNote(description="hello world").insert()

        assert EMBEDDER.calls[0][1] == ["hell"]

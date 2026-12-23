"""Clearing vector and fingerprint when an embedded source text becomes empty."""

from typing import Any

import pytest

from beanie import Document
from beanie._odm.embedding import source_fingerprint
from beanie._odm.fields import VectorIndex
from beanie.bulk import BulkWriter
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


def _index(**overrides: Any) -> VectorIndex:
    options: dict[str, Any] = {
        "name": "cleared_index",
        "path": "vec",
        "dimensions": 3,
        "similarity": "cosine",
        "source": "text",
        "embedder": EMBEDDER,
        "on_overflow": "truncate",
    }
    options.update(overrides)
    return VectorIndex(**options)


class TrackedNote(Document):
    text: str | None = None
    vec: list[float] | None = None

    class Settings:
        use_state_management = True
        search_indexes = [_index()]


class HashedNote(Document):
    text: str | None = None
    vec: list[float] | None = None
    vec_hash: str | None = None

    class Settings:
        search_indexes = [_index(fingerprint="vec_hash")]


class HashedTrackedNote(Document):
    text: str | None = None
    vec: list[float] | None = None
    vec_hash: str | None = None

    class Settings:
        use_state_management = True
        search_indexes = [_index(fingerprint="vec_hash")]


class ManualNote(Document):
    text: str | None = None
    vec: list[float] | None = None

    class Settings:
        auto_embed = False
        use_state_management = True
        search_indexes = [_index()]


async def _stored(model: type[Document], document: Document) -> dict[str, Any]:
    row = await model.get_pymongo_collection().find_one({"_id": document.id})
    assert row is not None
    return row


@pytest.mark.parametrize("empty", ["", "   ", None])
@pytest.mark.parametrize("write_method", ["save", "replace"])
async def test_emptied_text_clears_vector(
    write_method: str, empty: str | None
) -> None:
    EMBEDDER.reset()
    async with init(TrackedNote, skip_search_indexes=True):
        note = await TrackedNote(text="hello").insert()
        assert (await _stored(TrackedNote, note))["vec"] == [5.0, 104.0, 0.0]
        note.text = empty
        await getattr(note, write_method)()
        assert (await _stored(TrackedNote, note))["vec"] is None
        assert note.vec is None


async def test_emptied_text_clears_fingerprint_too() -> None:
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True):
        note = await HashedNote(text="hello").insert()
        assert (await _stored(HashedNote, note))[
            "vec_hash"
        ] == source_fingerprint("hello", "truncate")
        note.text = ""
        await note.save()
        row = await _stored(HashedNote, note)
        assert row["vec"] is None
        assert row["vec_hash"] is None


async def test_save_changes_clears_vector_too() -> None:
    EMBEDDER.reset()
    async with init(TrackedNote, skip_search_indexes=True):
        note = await TrackedNote(text="hello").insert()
        note.text = ""
        await note.save_changes()
        assert (await _stored(TrackedNote, note))["vec"] is None


async def test_document_empty_from_start_is_not_touched() -> None:
    EMBEDDER.reset()
    async with init(TrackedNote, skip_search_indexes=True):
        plain = await TrackedNote(text="").insert()
        assert (await _stored(TrackedNote, plain))["vec"] is None
        given = await TrackedNote(text="", vec=[1.0, 2.0, 3.0]).insert()
        assert (await _stored(TrackedNote, given))["vec"] == [1.0, 2.0, 3.0]
        await given.save()
        assert (await _stored(TrackedNote, given))["vec"] == [1.0, 2.0, 3.0]
        assert EMBEDDER.calls == []


async def test_explicit_vector_written_in_same_save_wins() -> None:
    EMBEDDER.reset()
    async with init(TrackedNote, skip_search_indexes=True):
        note = await TrackedNote(text="hello").insert()
        note.text = ""
        note.vec = [9.0, 9.0, 9.0]
        await note.save()
        assert (await _stored(TrackedNote, note))["vec"] == [9.0, 9.0, 9.0]


async def test_new_text_after_clearing_is_re_embedded() -> None:
    EMBEDDER.reset()
    async with init(TrackedNote, skip_search_indexes=True):
        note = await TrackedNote(text="hello").insert()
        note.text = ""
        await note.save()
        note.text = "abc"
        await note.save()
        assert (await _stored(TrackedNote, note))["vec"] == [3.0, 97.0, 0.0]


async def test_without_auto_embed_nothing_is_cleared() -> None:
    EMBEDDER.reset()
    async with init(ManualNote, skip_search_indexes=True):
        note = await ManualNote(text="hello", vec=[1.0, 2.0, 3.0]).insert()
        note.text = ""
        await note.save()
        assert (await _stored(ManualNote, note))["vec"] == [1.0, 2.0, 3.0]


async def test_reembed_clears_vector_of_row_with_empty_text() -> None:
    EMBEDDER.reset()
    async with init(TrackedNote, skip_search_indexes=True):
        note = await TrackedNote(text="hello").insert()
        empty = await TrackedNote(text="").insert()
        await TrackedNote.get_pymongo_collection().update_one(
            {"_id": note.id}, {"$set": {"text": ""}}
        )
        count = await TrackedNote.reembed()
        assert (await _stored(TrackedNote, note))["vec"] is None
        assert (await _stored(TrackedNote, empty))["vec"] is None
        assert count == 1


async def test_reembed_stale_clears_vector_and_hash_of_row_with_empty_text() -> (
    None
):
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True):
        note = await HashedNote(text="hello").insert()
        await HashedNote.get_pymongo_collection().update_one(
            {"_id": note.id}, {"$set": {"text": ""}}
        )
        count = await HashedNote.reembed_stale()
        row = await _stored(HashedNote, note)
        assert row["vec"] is None
        assert row["vec_hash"] is None
        assert count == 1


async def test_manual_embed_does_not_clear_existing_vector_without_text() -> (
    None
):
    EMBEDDER.reset()
    async with init(TrackedNote, skip_search_indexes=True):
        given = await TrackedNote(text=None, vec=[1.0, 2.0, 3.0]).insert()
        await given.embed()
        assert given.vec == [1.0, 2.0, 3.0]
        assert EMBEDDER.calls == []


async def test_baseline_decides_before_fingerprint_when_state_management_on() -> (
    None
):
    EMBEDDER.reset()
    async with init(HashedTrackedNote, skip_search_indexes=True):
        note = await HashedTrackedNote(text="hello").insert()
        note.text = ""
        note.vec = [9.0, 9.0, 9.0]
        await note.save()
        assert (await _stored(HashedTrackedNote, note))["vec"] == [
            9.0,
            9.0,
            9.0,
        ]
        other = await HashedTrackedNote(text="abc").insert()
        other.text = ""
        await other.save()
        row = await _stored(HashedTrackedNote, other)
        assert row["vec"] is None
        assert row["vec_hash"] is None


async def test_reembed_stale_clears_when_state_management_is_on() -> None:
    EMBEDDER.reset()
    async with init(HashedTrackedNote, skip_search_indexes=True):
        note = await HashedTrackedNote(text="hello").insert()
        await HashedTrackedNote.get_pymongo_collection().update_one(
            {"_id": note.id}, {"$set": {"text": ""}}
        )
        count = await HashedTrackedNote.reembed_stale()
        row = await _stored(HashedTrackedNote, note)
        assert row["vec"] is None
        assert row["vec_hash"] is None
        assert count == 1


@pytest.mark.parametrize("empty", ["", "   ", None])
@pytest.mark.parametrize("model", [HashedNote, HashedTrackedNote])
async def test_insert_with_empty_text_and_explicit_fingerprint_keeps_vector_and_hash(
    model: type[HashedNote] | type[HashedTrackedNote], empty: str | None
) -> None:
    EMBEDDER.reset()
    async with init(model, skip_search_indexes=True):
        note = await model(
            text=empty, vec=[1.0, 2.0, 3.0], vec_hash="abc"
        ).insert()
        row = await _stored(model, note)
        assert row["vec"] == [1.0, 2.0, 3.0]
        assert row["vec_hash"] == "abc"
        assert note.vec == [1.0, 2.0, 3.0]
        assert note.vec_hash == "abc"
        assert EMBEDDER.calls == []


async def test_insert_many_with_empty_text_and_explicit_fingerprint_keeps_vector_and_hash() -> (
    None
):
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True):
        note = HashedNote(text="", vec=[1.0, 2.0, 3.0], vec_hash="abc")
        await HashedNote.insert_many([note])
        row = await _stored(HashedNote, note)
        assert row["vec"] == [1.0, 2.0, 3.0]
        assert row["vec_hash"] == "abc"
        assert note.vec == [1.0, 2.0, 3.0]
        assert note.vec_hash == "abc"
        assert EMBEDDER.calls == []


async def test_bulk_insert_with_empty_text_and_explicit_fingerprint_keeps_vector_and_hash() -> (
    None
):
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True):
        note = HashedNote(text="", vec=[1.0, 2.0, 3.0], vec_hash="abc")
        async with BulkWriter() as writer:
            await HashedNote.insert_one(note, bulk_writer=writer)
        row = await _stored(HashedNote, note)
        assert row["vec"] == [1.0, 2.0, 3.0]
        assert row["vec_hash"] == "abc"
        assert note.vec == [1.0, 2.0, 3.0]
        assert note.vec_hash == "abc"
        assert EMBEDDER.calls == []


async def test_replace_many_clears_vector_and_fingerprint_when_text_becomes_empty() -> (
    None
):
    EMBEDDER.reset()
    async with init(HashedNote, skip_search_indexes=True):
        note = await HashedNote(text="hello").insert()
        assert (await _stored(HashedNote, note))[
            "vec_hash"
        ] == source_fingerprint("hello", "truncate")
        note.text = ""
        await HashedNote.replace_many([note])
        row = await _stored(HashedNote, note)
        assert row["vec"] is None
        assert row["vec_hash"] is None
        assert note.vec is None
        assert note.vec_hash is None

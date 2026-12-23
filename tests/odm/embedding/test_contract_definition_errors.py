"""Contract checks for invalid vector/embedding definitions and init path checks."""

from typing import Any

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie.exceptions import SearchDefinitionError
from beanie.fields import Embedded, Vector, VectorIndex
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder, UnusedEmbedder

pytestmark = pytest.mark.contract

UNUSED_EMBEDDER = UnusedEmbedder()


def _index(
    name: str,
    path: str,
    source: str,
    embedder: Any,
    **extra: Any,
) -> VectorIndex:
    return VectorIndex(
        name=name,
        path=path,
        dimensions=3,
        similarity="cosine",
        source=source,
        embedder=embedder,
        on_overflow="truncate",
        **extra,
    )


def test_vector_refuses_string_filters_instead_of_splitting_letters() -> None:
    bad_filters: Any = "category"
    with pytest.raises(ValidationError) as caught:
        Vector(dimensions=3, similarity="cosine", filters=bad_filters)
    assert caught.value.errors()[0]["loc"] == ("filters",)


@pytest.mark.parametrize("dimensions", [0, -1])
def test_vector_and_vector_index_refuse_non_positive_dimensions(
    dimensions: int,
) -> None:
    with pytest.raises(ValidationError) as caught:
        Vector(dimensions=dimensions, similarity="cosine")
    assert caught.value.errors()[0]["loc"] == ("dimensions",)

    with pytest.raises(ValidationError) as direct:
        VectorIndex(
            name="vec_idx",
            path="embedding",
            dimensions=dimensions,
            similarity="cosine",
        )
    assert "dimensions" in str(direct.value)


def test_vector_refuses_empty_name() -> None:
    with pytest.raises(ValidationError) as caught:
        Vector(dimensions=3, similarity="cosine", name="")
    assert caught.value.errors()[0]["loc"] == ("name",)


@pytest.mark.parametrize("field_name", ["name", "path"])
def test_vector_index_refuses_empty_name_or_path(field_name: str) -> None:
    values: dict[str, Any] = {"name": "vec_idx", "path": "embedding"}
    values[field_name] = ""
    with pytest.raises(ValidationError) as caught:
        VectorIndex(dimensions=3, similarity="cosine", **values)
    assert field_name in str(caught.value)


def test_embedded_refuses_string_filters() -> None:
    bad_filters: Any = "category"
    with pytest.raises(ValidationError) as caught:
        Embedded(
            embedder=UNUSED_EMBEDDER,
            dimensions=3,
            similarity="cosine",
            filters=bad_filters,
        )
    assert caught.value.errors()[0]["loc"] == ("filters",)


@pytest.mark.parametrize("dimensions", [0, -1])
def test_embedded_refuses_non_positive_dimensions(dimensions: int) -> None:
    with pytest.raises(ValidationError, match="dimensions"):
        Embedded(
            embedder=UNUSED_EMBEDDER,
            dimensions=dimensions,
            similarity="cosine",
        )


@pytest.mark.parametrize("field_name", ["name", "vector_field", "hash_field"])
def test_embedded_refuses_empty_identifier_names(field_name: str) -> None:
    with pytest.raises(ValidationError, match=field_name):
        Embedded(
            embedder=UNUSED_EMBEDDER,
            dimensions=3,
            similarity="cosine",
            **{field_name: ""},
        )


async def test_unknown_source_path_fails_at_init_even_with_auto_embed_off() -> (
    None
):
    class MissingSourceNote(Document):
        text: str | None = None
        vec: list[float] | None = None

        class Settings:
            auto_embed = False
            search_indexes = [
                _index("missing_source", "vec", "nonexistent", UNUSED_EMBEDDER)
            ]

    with pytest.raises(SearchDefinitionError, match="nonexistent") as caught:
        async with init(MissingSourceNote, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Start the path with the name of a field of the model."
    )


async def test_unknown_vector_path_fails_at_init() -> None:
    class MissingVectorNote(Document):
        text: str | None = None

        class Settings:
            search_indexes = [
                _index("missing_vec", "no_vec", "text", UNUSED_EMBEDDER)
            ]

    with pytest.raises(SearchDefinitionError, match="no_vec") as caught:
        async with init(MissingVectorNote, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Start the path with the name of a field of the model."
    )


FIRST_EMBEDDER = RecordingEmbedder()
SECOND_EMBEDDER = RecordingEmbedder()


class DualIndexNote(Document):
    primary_text: str | None = None
    primary_vec: list[float] | None = None
    primary_hash: str | None = None
    secondary_text: str | None = None
    secondary_vec: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [
            _index(
                "primary",
                "primary_vec",
                "primary_text",
                FIRST_EMBEDDER,
                fingerprint="primary_hash",
            ),
            _index(
                "secondary",
                "secondary_vec",
                "secondary_text",
                SECOND_EMBEDDER,
            ),
        ]


async def test_reembed_stale_ignores_index_without_fingerprint() -> None:
    FIRST_EMBEDDER.reset()
    SECOND_EMBEDDER.reset()
    async with init(DualIndexNote, skip_search_indexes=True):
        await DualIndexNote(
            primary_text="alpha", secondary_text="beta"
        ).insert()

        for _ in range(3):
            await DualIndexNote.reembed_stale()

        assert SECOND_EMBEDDER.calls == []
        assert len(FIRST_EMBEDDER.calls) == 1
        stored = await DualIndexNote.get_pymongo_collection().find_one({})
        assert stored is not None
        assert stored["primary_vec"] == [5.0, float(ord("a")), 0.0]
        assert stored.get("secondary_vec") is None


INTERLEAVER = RecordingEmbedder()


class GuardedNote(Document):
    text: str | None = None
    vec: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [_index("guarded", "vec", "text", INTERLEAVER)]


async def test_reembed_skips_row_whose_text_changed_during_embed() -> None:
    INTERLEAVER.reset()
    async with init(GuardedNote, skip_search_indexes=True):
        note = await GuardedNote(text="old text").insert()

        async def mutate_row() -> None:
            await GuardedNote.get_pymongo_collection().update_one(
                {"_id": note.id}, {"$set": {"text": "new text"}}
            )

        INTERLEAVER.hook = mutate_row
        assert await GuardedNote.reembed() == 0
        stored = await GuardedNote.get_pymongo_collection().find_one(
            {"_id": note.id}
        )
        assert stored is not None
        assert stored["text"] == "new text"
        assert stored.get("vec") is None


async def test_reembed_does_not_count_row_deleted_during_embed() -> None:
    INTERLEAVER.reset()
    async with init(GuardedNote, skip_search_indexes=True):
        note = await GuardedNote(text="old text").insert()

        async def delete_row() -> None:
            await GuardedNote.get_pymongo_collection().delete_one(
                {"_id": note.id}
            )

        INTERLEAVER.hook = delete_row
        assert await GuardedNote.reembed() == 0


async def test_reembed_writes_and_counts_unchanged_row() -> None:
    INTERLEAVER.reset()
    async with init(GuardedNote, skip_search_indexes=True):
        note = await GuardedNote(text="steady text").insert()
        assert await GuardedNote.reembed() == 1
        stored = await GuardedNote.get_pymongo_collection().find_one(
            {"_id": note.id}
        )
        assert stored is not None
        assert stored["vec"] == [11.0, float(ord("s")), 0.0]

"""`Model.search_indexes()` returns the effective search index definitions of a
model, the ones `init_beanie` builds. Atlas filters a vector search only on
the fields named in the index filters, so for a model with soft delete the
stored deleted key is already in the filters of every vector index, auto
embed index and annotated vector. A model without soft delete is not
changed."""

from typing import Annotated

import pytest

from beanie import Document
from beanie.fields import AutoEmbedIndex, Vector, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.contract


class SoftVectorNote(Document):
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        search_indexes = [
            VectorIndex(
                name="plain",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            ),
            VectorIndex(
                name="with_filters",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["category"],
            ),
            VectorIndex(
                name="already",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_deleted_at"],
            ),
        ]


class SoftAnnotatedNote(Document):
    embedding: Annotated[
        list[float], Vector(dimensions=3, similarity="cosine")
    ]

    class Settings:
        use_soft_delete = True


class SoftAutoNote(Document):
    description: str = ""

    class Settings:
        use_soft_delete = True
        search_indexes = [
            AutoEmbedIndex(name="auto", path="description", model="voyage-4")
        ]


class NamedKeyVectorNote(Document):
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        deleted_key = "gone"
        search_indexes = [
            VectorIndex(
                name="plain",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class PlainVectorNote(Document):
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="plain",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class SoftMixedNote(Document):
    embedding: Annotated[
        list[float], Vector(dimensions=3, similarity="cosine")
    ]
    description: str = ""

    class Settings:
        use_soft_delete = True
        search_indexes = [
            AutoEmbedIndex(name="auto", path="description", model="voyage-4"),
            VectorIndex(
                name="declared",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            ),
        ]


def filters_by_name(model):
    return {index.name: index.filters for index in model.search_indexes()}


async def test_every_vector_index_of_a_soft_delete_model_filters_the_mark():
    async with init(SoftVectorNote, skip_search_indexes=True):
        assert filters_by_name(SoftVectorNote) == {
            "plain": ["_deleted_at"],
            "with_filters": ["category", "_deleted_at"],
            "already": ["_deleted_at"],
        }


async def test_annotated_and_auto_embed_indexes_filter_the_mark_too():
    async with init(SoftAnnotatedNote, SoftAutoNote, skip_search_indexes=True):
        assert filters_by_name(SoftAnnotatedNote) == {
            "embedding_vector": ["_deleted_at"]
        }
        assert filters_by_name(SoftAutoNote) == {"auto": ["_deleted_at"]}


async def test_the_v2_compatibility_key_is_in_the_filters():
    async with init(
        SoftVectorNote, v2_compatibility=True, skip_search_indexes=True
    ):
        filters = filters_by_name(SoftVectorNote)
        assert filters["plain"] == ["deleted_at"]
        assert filters["with_filters"] == ["category", "deleted_at"]


async def test_a_custom_deleted_key_is_in_the_filters():
    async with init(NamedKeyVectorNote, skip_search_indexes=True):
        assert filters_by_name(NamedKeyVectorNote) == {"plain": ["gone"]}


async def test_a_model_without_soft_delete_has_no_mark_in_the_filters():
    async with init(PlainVectorNote, skip_search_indexes=True):
        assert filters_by_name(PlainVectorNote) == {"plain": []}


async def test_the_returned_indexes_are_copies():
    async with init(SoftVectorNote, skip_search_indexes=True):
        first = SoftVectorNote.search_indexes()
        first[1].filters.append("changed")
        first[1].filters.clear()
        first.pop()
        assert filters_by_name(SoftVectorNote) == {
            "plain": ["_deleted_at"],
            "with_filters": ["category", "_deleted_at"],
            "already": ["_deleted_at"],
        }


async def test_a_hand_written_mark_stays_and_the_v2_key_is_added():
    async with init(
        SoftVectorNote, v2_compatibility=True, skip_search_indexes=True
    ):
        assert filters_by_name(SoftVectorNote)["already"] == [
            "_deleted_at",
            "deleted_at",
        ]


async def test_settings_indexes_come_first_then_the_annotated_ones():
    async with init(SoftMixedNote, skip_search_indexes=True):
        indexes = SoftMixedNote.search_indexes()
        assert [index.name for index in indexes] == [
            "auto",
            "declared",
            "embedding_vector",
        ]
        assert all(index.filters == ["_deleted_at"] for index in indexes)

"""Embedding through dotted paths on nested models, dicts, and aliased fields."""

import warnings
from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie._odm.actions import before_field_change
from beanie._odm.fields import VectorIndex
from beanie.exceptions import SearchDefinitionError, StaleEmbeddingWarning
from beanie.operators import Set
from tests.support.database import init
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


def _index(source: str, path: str) -> VectorIndex:
    return VectorIndex(
        name="nested_index",
        path=path,
        dimensions=3,
        similarity="cosine",
        source=source,
        embedder=EMBEDDER,
        on_overflow="truncate",
    )


class MetaPart(BaseModel):
    title: str | None = None
    embedding: list[float] | None = None


class NestedNote(Document):
    meta: MetaPart = Field(default_factory=MetaPart)
    note: str = ""

    class Settings:
        use_state_management = True
        search_indexes = [_index("meta.title", "meta.embedding")]


class DictNestedNote(Document):
    payload: dict[str, Any] = Field(default_factory=dict)

    class Settings:
        use_state_management = True
        search_indexes = [_index("payload.title", "payload.embedding")]


class MissingTargetNote(Document):
    title: str | None = None
    meta: MetaPart | None = None

    class Settings:
        use_state_management = True
        search_indexes = [_index("title", "meta.embedding")]


class NoNullsNote(Document):
    description: str | None = None
    embedding: list[float] | None = None
    extra: str | None = "initial"

    class Settings:
        use_state_management = True
        keep_nulls = False
        search_indexes = [_index("description", "embedding")]


class AliasedNote(Document):
    text: str | None = Field(default=None, alias="storedText")
    vector: list[float] | None = Field(default=None, alias="storedVector")

    class Settings:
        use_state_management = True
        search_indexes = [_index("storedText", "storedVector")]


class AddressPart(BaseModel):
    city: str = "Paris"
    street: str = "Rue 1"


HOOK_CALLS: list[str] = []


class HookedNote(Document):
    address: AddressPart = Field(default_factory=AddressPart)

    @before_field_change("address.city")
    def note_city_change(self) -> None:
        HOOK_CALLS.append("city")

    class Settings:
        use_state_management = True


async def test_nested_source_and_vector_are_embedded_on_insert() -> None:
    EMBEDDER.reset()
    async with init(NestedNote, skip_search_indexes=True):
        doc = await NestedNote(meta=MetaPart(title="hello")).insert()

        assert doc.meta.embedding == [5.0, float(ord("h")), 0.0]
        stored = await NestedNote.get(doc.id)
        assert stored is not None
        assert stored.meta.embedding == [5.0, float(ord("h")), 0.0]


async def test_nested_dict_source_and_vector_are_embedded_on_insert() -> None:
    EMBEDDER.reset()
    async with init(DictNestedNote, skip_search_indexes=True):
        doc = await DictNestedNote(payload={"title": "hello"}).insert()

        assert doc.payload["embedding"] == [5.0, float(ord("h")), 0.0]
        stored = await DictNestedNote.get(doc.id)
        assert stored is not None
        assert stored.payload["embedding"] == [5.0, float(ord("h")), 0.0]


async def test_nested_source_is_re_embedded_only_when_it_changes() -> None:
    EMBEDDER.reset()
    async with init(NestedNote, skip_search_indexes=True):
        doc = await NestedNote(meta=MetaPart(title="hello")).insert()
        EMBEDDER.calls.clear()

        doc.note = "unrelated"
        await doc.save()
        assert EMBEDDER.calls == []

        doc.meta.title = "hello world"
        await doc.save()
        assert len(EMBEDDER.calls) == 1
        stored = await NestedNote.get(doc.id)
        assert stored is not None
        assert stored.meta.embedding == [11.0, float(ord("h")), 0.0]


async def test_nested_vector_set_together_with_source_is_kept() -> None:
    EMBEDDER.reset()
    async with init(NestedNote, skip_search_indexes=True):
        doc = await NestedNote(meta=MetaPart(title="hello")).insert()
        EMBEDDER.calls.clear()

        doc.meta.title = "new"
        doc.meta.embedding = [7.0, 7.0, 7.0]
        await doc.save()

        assert EMBEDDER.calls == []
        stored = await NestedNote.get(doc.id)
        assert stored is not None
        assert stored.meta.embedding == [7.0, 7.0, 7.0]


async def test_save_changes_persists_nested_vector() -> None:
    EMBEDDER.reset()
    async with init(NestedNote, skip_search_indexes=True):
        doc = await NestedNote(meta=MetaPart(title="hello")).insert()

        doc.meta.title = "hi"
        await doc.save_changes()

        stored = await NestedNote.get(doc.id)
        assert stored is not None
        assert stored.meta.embedding == [2.0, float(ord("h")), 0.0]


async def test_missing_nested_source_object_is_skipped() -> None:
    EMBEDDER.reset()

    class OptionalMetaNote(Document):
        meta: MetaPart | None = None

        class Settings:
            use_state_management = True
            search_indexes = [_index("meta.title", "meta.embedding")]

    async with init(OptionalMetaNote, skip_search_indexes=True):
        doc = await OptionalMetaNote().insert()

        assert doc.meta is None
        assert EMBEDDER.calls == []


async def test_missing_intermediate_target_raises_search_definition_error() -> (
    None
):
    EMBEDDER.reset()
    async with init(MissingTargetNote, skip_search_indexes=True):
        with pytest.raises(
            SearchDefinitionError, match=r"meta\.embedding"
        ) as caught:
            await MissingTargetNote(title="hello", meta=None).insert()
        assert (
            caught.value.beanie_hint
            == "Give the nested model a value before the document is saved, or use a path that always exists."
        )


async def test_field_turning_to_none_with_keep_nulls_false_still_re_embeds() -> (
    None
):
    EMBEDDER.reset()
    async with init(NoNullsNote, skip_search_indexes=True):
        doc = await NoNullsNote(description="hello").insert()
        EMBEDDER.calls.clear()

        doc.description = "hello world"
        doc.extra = None
        await doc.save()

        assert len(EMBEDDER.calls) == 1
        stored = await NoNullsNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [11.0, float(ord("h")), 0.0]


async def test_aliased_source_and_vector_are_tracked() -> None:
    EMBEDDER.reset()
    async with init(AliasedNote, skip_search_indexes=True):
        doc = await AliasedNote(storedText="hello").insert()
        assert doc.vector == [5.0, float(ord("h")), 0.0]
        EMBEDDER.calls.clear()

        doc.text = "hello world"
        await doc.save()

        assert len(EMBEDDER.calls) == 1
        stored = await AliasedNote.get(doc.id)
        assert stored is not None
        assert stored.vector == [11.0, float(ord("h")), 0.0]


async def test_setting_parent_object_in_update_warns() -> None:
    EMBEDDER.reset()
    async with init(NestedNote, skip_search_indexes=True):
        doc = await NestedNote(meta=MetaPart(title="hello")).insert()

        with pytest.warns(
            StaleEmbeddingWarning,
            match=r"changes 'meta\.title' but not 'meta\.embedding'",
        ):
            await NestedNote.find(NestedNote.id == doc.id).update(
                Set({NestedNote.meta: {"title": "replaced directly"}})
            )


async def test_setting_nested_source_in_update_warns_unless_vector_included() -> (
    None
):
    EMBEDDER.reset()
    async with init(NestedNote, skip_search_indexes=True):
        doc = await NestedNote(meta=MetaPart(title="hello")).insert()

        with pytest.warns(
            StaleEmbeddingWarning,
            match=r"changes 'meta\.title' but not 'meta\.embedding'",
        ):
            await NestedNote.find(NestedNote.id == doc.id).update(
                Set({"meta.title": "changed"})
            )
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            await NestedNote.find(NestedNote.id == doc.id).update(
                Set(
                    {
                        "meta.title": "changed",
                        "meta.embedding": [1.0, 2.0, 3.0],
                    }
                )
            )


async def test_field_change_hook_watches_nested_path() -> None:
    HOOK_CALLS.clear()
    async with init(HookedNote, skip_search_indexes=True):
        doc = await HookedNote().insert()
        HOOK_CALLS.clear()

        doc.address.street = "Rue 2"
        await doc.save()
        assert HOOK_CALLS == []

        doc.address.city = "Rome"
        await doc.save()
        assert HOOK_CALLS == ["city"]

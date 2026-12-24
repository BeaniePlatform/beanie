"""Manual embedding: doc.embed(), Model.reembed(), Model.reembed_stale(), guarded writes, and cache invalidation."""

import warnings
from typing import Any

import pytest
from pydantic import BaseModel, Field
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from beanie import Document, DocumentConfig
from beanie._odm.actions import before_field_change
from beanie._odm.embedding import source_fingerprint
from beanie._odm.fields import VectorIndex
from beanie.exceptions import (
    ChangeTrackingWarning,
    ExternalError,
    SearchDefinitionError,
    StaleEmbeddingWarning,
    UsageError,
)
from tests.support.database import (
    init,
    init_on,
    server_dsn,
    unique_database_name,
)
from tests.support.embedding import RecordingEmbedder
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


def _index(**overrides: Any) -> VectorIndex:
    options: dict[str, Any] = {
        "name": "manual_index",
        "path": "embedding",
        "dimensions": 3,
        "similarity": "cosine",
        "source": "description",
        "embedder": EMBEDDER,
        "on_overflow": "truncate",
    }
    options.update(overrides)
    return VectorIndex(**options)


def _vector_of(text: str) -> list[float]:
    return [float(len(text)), float(ord(text[0])), 0.0]


class MetaPart(BaseModel):
    title: str | None = None
    embedding: list[float] | None = None


class ManualArticle(Document):
    description: str | None = None
    note: str = ""
    embedding: list[float] | None = None

    beanie_config = DocumentConfig(
        auto_embed=False,
        search_indexes=[_index()],
    )


class TrackedArticle(Document):
    description: str | None = None
    note: str = ""
    embedding: list[float] | None = None

    beanie_config = DocumentConfig(
        use_state_management=True,
        search_indexes=[_index()],
    )


class NestedArticle(Document):
    meta: MetaPart = Field(default_factory=MetaPart)
    note: str = ""

    class Settings:
        auto_embed = False
        search_indexes = [_index(source="meta.title", path="meta.embedding")]


class FingerprintedArticle(Document):
    description: str | None = None
    note: str = ""
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        auto_embed = False
        search_indexes = [_index(fingerprint="embedding_hash")]


class CachedArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        use_cache = True
        search_indexes = [_index()]


class CachedRevisedArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        use_cache = True
        use_revision = True
        search_indexes = [_index()]


class PlainArticle(Document):
    body: str


class StatelessArticle(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        search_indexes = [_index()]


class HooklessArticle(Document):
    title: str = ""

    @before_field_change("title")
    def note_change(self) -> None:
        return None


class TrackedHookArticle(Document):
    title: str = ""

    @before_field_change("title")
    def note_change(self) -> None:
        return None

    beanie_config = DocumentConfig(use_state_management=True)


async def test_embed_refreshes_a_stale_vector_even_with_auto_embed_off() -> (
    None
):
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        doc = await ManualArticle(
            description="hello", embedding=[9.0, 9.0, 9.0]
        ).insert()
        assert EMBEDDER.calls == []

        await doc.embed()

        assert doc.embedding == _vector_of("hello")
        assert len(EMBEDDER.calls) == 1


async def test_embed_does_not_save() -> None:
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        doc = await ManualArticle(description="hello").insert()

        await doc.embed()

        stored = await ManualArticle.get(doc.id)
        assert stored is not None
        assert stored.embedding is None

        await doc.save()
        stored = await ManualArticle.get(doc.id)
        assert stored is not None
        assert stored.embedding == _vector_of("hello")


async def test_embed_skips_an_empty_text() -> None:
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        doc = await ManualArticle(description=None).insert()

        await doc.embed()

        assert doc.embedding is None
        assert EMBEDDER.calls == []


async def test_embed_works_on_a_nested_source() -> None:
    EMBEDDER.reset()
    async with init(NestedArticle, skip_search_indexes=True):
        doc = await NestedArticle(meta=MetaPart(title="hello")).insert()

        await doc.embed()

        assert doc.meta.embedding == _vector_of("hello")


async def test_reembed_refreshes_matching_documents_and_only_the_vector() -> (
    None
):
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        first = await ManualArticle(description="alpha", note="one").insert()
        second = await ManualArticle(description="beta", note="two").insert()
        await ManualArticle.find(ManualArticle.id == first.id).update(
            {"$set": {"description": "changed behind Beanie's back"}}
        )
        await ManualArticle.find(ManualArticle.id == first.id).update(
            {"$set": {"note": "edited meanwhile"}}
        )
        EMBEDDER.calls.clear()

        count = await ManualArticle.reembed(ManualArticle.id == first.id)

        assert count == 1
        assert len(EMBEDDER.calls) == 1
        stored = await ManualArticle.get(first.id)
        assert stored is not None
        assert stored.embedding == _vector_of("changed behind Beanie's back")
        assert stored.note == "edited meanwhile"
        untouched = await ManualArticle.get(second.id)
        assert untouched is not None
        assert untouched.embedding is None


async def test_reembed_without_criteria_covers_the_collection_in_batches() -> (
    None
):
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        await ManualArticle.insert_many(
            [ManualArticle(description=f"text {index}") for index in range(5)]
        )
        EMBEDDER.calls.clear()

        count = await ManualArticle.reembed(batch_size=2)

        assert count == 5
        assert [len(call[1]) for call in EMBEDDER.calls] == [2, 2, 1]
        for stored in await ManualArticle.find_all().to_list():
            assert stored.embedding == _vector_of(stored.description or "")


async def test_reembed_skips_documents_without_text() -> None:
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        await ManualArticle(description=None).insert()
        await ManualArticle(description="alpha").insert()
        EMBEDDER.calls.clear()

        count = await ManualArticle.reembed()

        assert count == 1


async def test_reembed_writes_a_nested_vector() -> None:
    EMBEDDER.reset()
    async with init(NestedArticle, skip_search_indexes=True):
        doc = await NestedArticle(
            meta=MetaPart(title="hello"), note="keep"
        ).insert()

        await NestedArticle.reembed()

        stored = await NestedArticle.get(doc.id)
        assert stored is not None
        assert stored.meta.embedding == _vector_of("hello")
        assert stored.note == "keep"


async def test_reembed_guards_against_concurrent_source_text_edits() -> None:
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        doc = await ManualArticle(description="original").insert()

        async def _concurrent_edit() -> None:
            await ManualArticle.find(ManualArticle.id == doc.id).update(
                {"$set": {"description": "newer text"}}
            )

        EMBEDDER.hook = _concurrent_edit
        count = await ManualArticle.reembed()

        assert count == 0
        stored = await ManualArticle.get(doc.id)
        assert stored is not None
        assert stored.description == "newer text"
        assert stored.embedding is None


async def test_reembed_invalidates_model_cache() -> None:
    EMBEDDER.reset()
    async with init(CachedArticle, skip_search_indexes=True):
        doc = await CachedArticle(description="cached").insert()
        before = await CachedArticle.find_one(CachedArticle.id == doc.id)
        assert before is not None
        assert before.embedding is None

        count = await CachedArticle.reembed()

        assert count == 1
        after = await CachedArticle.find_one(CachedArticle.id == doc.id)
        assert after is not None
        assert after.embedding == _vector_of("cached")


async def test_reembed_stale_only_embeds_stale_rows() -> None:
    EMBEDDER.reset()
    async with init(FingerprintedArticle, skip_search_indexes=True):
        fresh = await FingerprintedArticle(
            description="fresh",
            embedding=_vector_of("fresh"),
            embedding_hash=source_fingerprint("fresh", "truncate"),
        ).insert()
        stale = await FingerprintedArticle(
            description="updated",
            embedding=[9.0, 9.0, 9.0],
            embedding_hash=source_fingerprint("old", "truncate"),
        ).insert()

        count = await FingerprintedArticle.reembed_stale()

        assert count == 1
        assert [call[1] for call in EMBEDDER.calls] == [["updated"]]
        reloaded_fresh = await FingerprintedArticle.get(fresh.id)
        reloaded_stale = await FingerprintedArticle.get(stale.id)
        assert reloaded_fresh is not None
        assert reloaded_fresh.embedding == _vector_of("fresh")
        assert reloaded_stale is not None
        assert reloaded_stale.embedding == _vector_of("updated")
        assert reloaded_stale.embedding_hash == source_fingerprint(
            "updated", "truncate"
        )


async def test_reembed_stale_guards_against_concurrent_source_text_edits() -> (
    None
):
    EMBEDDER.reset()
    async with init(FingerprintedArticle, skip_search_indexes=True):
        stale = await FingerprintedArticle(
            description="stale text",
            embedding=[9.0, 9.0, 9.0],
            embedding_hash=source_fingerprint("old", "truncate"),
        ).insert()

        async def _concurrent_edit() -> None:
            await FingerprintedArticle.find(
                FingerprintedArticle.id == stale.id
            ).update({"$set": {"description": "concurrently edited"}})

        EMBEDDER.hook = _concurrent_edit
        count = await FingerprintedArticle.reembed_stale()

        assert count == 0
        stored = await FingerprintedArticle.get(stale.id)
        assert stored is not None
        assert stored.description == "concurrently edited"
        assert stored.embedding == [9.0, 9.0, 9.0]
        assert stored.embedding_hash == source_fingerprint("old", "truncate")


async def test_reembed_stale_refuses_model_without_fingerprint() -> None:
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        with pytest.raises(
            SearchDefinitionError, match="fingerprint"
        ) as caught:
            await ManualArticle.reembed_stale()
        assert caught.value.beanie_hint


async def test_a_model_without_an_embedding_index_cannot_reembed() -> None:
    async with init(PlainArticle):
        with pytest.raises(SearchDefinitionError, match="embedder") as caught:
            await PlainArticle.reembed()
        assert caught.value.beanie_hint


@pytest.mark.parametrize("bad_batch_size", [0, -1, -5, True, False, 1.5])
async def test_reembed_refuses_invalid_batch_size(
    bad_batch_size: Any,
) -> None:
    EMBEDDER.reset()
    async with init(ManualArticle, skip_search_indexes=True):
        with pytest.raises(UsageError, match="batch_size") as caught:
            await ManualArticle.reembed(batch_size=bad_batch_size)
        assert caught.value.beanie_hint


@pytest.mark.parametrize("bad_batch_size", [0, -1, -5, True, False, 1.5])
async def test_reembed_stale_refuses_invalid_batch_size(
    bad_batch_size: Any,
) -> None:
    EMBEDDER.reset()
    async with init(FingerprintedArticle, skip_search_indexes=True):
        with pytest.raises(UsageError, match="batch_size") as caught:
            await FingerprintedArticle.reembed_stale(batch_size=bad_batch_size)
        assert caught.value.beanie_hint


async def test_reembed_wraps_bulk_write_driver_error_with_place() -> None:
    EMBEDDER.reset()
    app_name = unique_app_name()
    db_name = unique_database_name("reembed_fail")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        try:
            await init_on(
                client[db_name], ManualArticle, skip_search_indexes=True
            )
            await ManualArticle(description="hello").insert()
            async with failpoint(
                client,
                data={"failCommands": ["update"], "errorCode": 13},
            ):
                with pytest.raises(ExternalError) as caught:
                    await ManualArticle.reembed()
            assert caught.value.database == db_name
            assert (
                caught.value.collection
                == ManualArticle.beanie_model.collection_name
            )
            assert caught.value.beanie_hint
            assert isinstance(caught.value.__cause__, PyMongoError)
        finally:
            await client.drop_database(db_name)


async def test_init_warns_when_embedding_cannot_follow_text_changes() -> None:
    with pytest.warns(StaleEmbeddingWarning, match="use_state_management"):
        async with init(StatelessArticle, skip_search_indexes=True):
            pass


async def test_init_does_not_warn_with_state_management_or_auto_embed_off() -> (
    None
):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        async with init(
            TrackedArticle, ManualArticle, skip_search_indexes=True
        ):
            pass


async def test_init_warns_when_a_hook_cannot_see_changes() -> None:
    with pytest.warns(ChangeTrackingWarning, match="use_state_management"):
        async with init(HooklessArticle, skip_search_indexes=True):
            pass
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        async with init(TrackedHookArticle, skip_search_indexes=True):
            pass


async def test_reembed_resets_cache_and_keeps_revision_unchanged() -> None:
    EMBEDDER.reset()
    async with init(CachedRevisedArticle, skip_search_indexes=True):
        article = await CachedRevisedArticle(description="hello").insert()
        revision_before = article.beanie_state.revision_id
        assert revision_before is not None
        cached = await CachedRevisedArticle.find_one(
            CachedRevisedArticle.id == article.id
        )
        assert cached is not None
        assert cached.embedding is None

        count = await CachedRevisedArticle.reembed()
        assert count == 1

        after = await CachedRevisedArticle.find_one(
            CachedRevisedArticle.id == article.id
        )
        assert after is not None
        assert after.embedding == _vector_of("hello")
        assert after.beanie_state.revision_id == revision_before

"""Automatic embedding on write paths, skip_actions, stale warnings, and insert_many order."""

import warnings
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie._odm.fields import VectorIndex
from beanie._odm.fields.vector import EmbeddingProvider
from beanie.actions import Before, SkipActionsOn
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    SearchDefinitionError,
    StaleEmbeddingWarning,
)
from beanie.fields import Link, WriteRules
from beanie.operators import Set
from tests.support.database import init, init_on, scratch_database
from tests.support.embedding import RecordingEmbedder

pytestmark = pytest.mark.feature

EMBEDDER = RecordingEmbedder()


def _index(**overrides: Any) -> VectorIndex:
    options: dict[str, Any] = {
        "name": "embedding_index",
        "path": "embedding",
        "dimensions": 3,
        "similarity": "cosine",
        "source": "description",
        "embedder": EMBEDDER,
        "on_overflow": "truncate",
    }
    options.update(overrides)
    return VectorIndex(**options)


class EmbeddedNote(Document):
    description: str | None = None
    note: str = ""
    embedding: list[float] | None = None

    class Settings:
        use_state_management = True
        search_indexes = [_index()]


class StatelessNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        search_indexes = [_index()]


class ManualNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        auto_embed = False
        search_indexes = [_index()]


class StrictNote(Document):
    description: str | None = None
    embedding: list[float] | None = None

    class Settings:
        use_state_management = True
        search_indexes = [_index(on_overflow="error")]


class TopicTag(Document):
    label: str = "general"


class LinkedArticle(Document):
    description: str = "text"
    embedding: list[float] | None = None
    tag: Link[TopicTag] | None = None

    class Settings:
        use_state_management = True
        search_indexes = [_index(name="linked_article_index")]


async def test_insert_embeds_source_text_into_vector_field() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()

        assert doc.embedding == [5.0, float(ord("h")), 0.0]
        stored = await EmbeddedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [5.0, float(ord("h")), 0.0]
        assert [call[0] for call in EMBEDDER.calls] == ["documents"]


async def test_explicit_vector_on_insert_is_respected() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(
            description="hello", embedding=[9.0, 9.0, 9.0]
        ).insert()

        assert doc.embedding == [9.0, 9.0, 9.0]
        assert EMBEDDER.calls == []


async def test_missing_source_text_leaves_vector_empty() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description=None).insert()

        assert doc.embedding is None
        assert EMBEDDER.calls == []


async def test_save_re_embeds_only_when_source_changed() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()
        EMBEDDER.calls.clear()

        doc.note = "unrelated"
        await doc.save()
        assert EMBEDDER.calls == []

        doc.description = "hello world"
        await doc.save()
        assert len(EMBEDDER.calls) == 1
        stored = await EmbeddedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [11.0, float(ord("h")), 0.0]


async def test_save_changes_persists_recomputed_vector() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()
        EMBEDDER.calls.clear()

        doc.description = "hi"
        await doc.save_changes()

        stored = await EmbeddedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [2.0, float(ord("h")), 0.0]


async def test_changing_source_and_vector_together_keeps_explicit_vector() -> (
    None
):
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()
        EMBEDDER.calls.clear()

        doc.description = "new text"
        doc.embedding = [7.0, 7.0, 7.0]
        await doc.save()

        assert EMBEDDER.calls == []
        stored = await EmbeddedNote.get(doc.id)
        assert stored is not None
        assert stored.embedding == [7.0, 7.0, 7.0]


async def test_without_state_management_only_missing_vector_is_embedded() -> (
    None
):
    EMBEDDER.reset()
    async with scratch_database("stateless_embed") as database:
        with pytest.warns(
            StaleEmbeddingWarning,
            match="use_state_management is off",
        ):
            await init_on(database, StatelessNote, skip_search_indexes=True)
        doc = await StatelessNote(description="hello").insert()
        EMBEDDER.calls.clear()

        doc.description = "changed but vector exists"
        await doc.save()

        assert EMBEDDER.calls == []


async def test_auto_embed_off_never_calls_provider() -> None:
    EMBEDDER.reset()
    async with init(ManualNote, skip_search_indexes=True):
        doc = await ManualNote(description="hello").insert()

        assert doc.embedding is None
        assert EMBEDDER.calls == []


async def test_on_overflow_is_forwarded_to_provider_as_truncate() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, StrictNote, skip_search_indexes=True):
        await EmbeddedNote(description="hello").insert()
        await StrictNote(description="hello").insert()

        assert [call[2] for call in EMBEDDER.calls] == [
            {"truncate": True},
            {"truncate": False},
        ]


def test_source_and_embedder_must_be_declared_together() -> None:
    with pytest.raises(
        ValidationError,
        match="VectorIndex needs both source and embedder, or neither",
    ):
        VectorIndex(
            name="missing_embedder",
            path="embedding",
            dimensions=3,
            similarity="cosine",
            source="description",
            on_overflow="truncate",
        )
    with pytest.raises(
        ValidationError,
        match="VectorIndex needs both source and embedder, or neither",
    ):
        VectorIndex(
            name="missing_source",
            path="embedding",
            dimensions=3,
            similarity="cosine",
            embedder=EMBEDDER,
            on_overflow="truncate",
        )


async def test_unknown_source_field_fails_at_init() -> None:
    class BadSourceNote(Document):
        embedding: list[float] | None = None

        class Settings:
            use_state_management = True
            search_indexes = [_index(source="missing_field")]

    with pytest.raises(SearchDefinitionError, match="missing_field") as caught:
        async with init(BadSourceNote, skip_search_indexes=True):
            pass
    assert (
        caught.value.beanie_hint
        == "Start the path with the name of a field of the model."
    )


async def test_real_pydantic_ai_embedder_satisfies_protocol() -> None:
    pydantic_ai = pytest.importorskip("pydantic_ai")
    embeddings = pytest.importorskip("pydantic_ai.embeddings")
    embedder = pydantic_ai.Embedder(
        embeddings.TestEmbeddingModel(dimensions=3)
    )
    assert isinstance(embedder, EmbeddingProvider)

    class RealProviderNote(Document):
        description: str | None = None
        embedding: list[float] | None = None

        class Settings:
            use_state_management = True
            search_indexes = [_index(embedder=embedder)]

    async with init(RealProviderNote, skip_search_indexes=True):
        doc = await RealProviderNote(description="hello").insert()

        assert doc.embedding is not None
        assert len(doc.embedding) == 3


async def test_insert_many_embeds_pending_documents_in_one_batch() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        documents = [
            EmbeddedNote(description="alpha"),
            EmbeddedNote(description="beta"),
            EmbeddedNote(description="preset", embedding=[9.0, 9.0, 9.0]),
            EmbeddedNote(description=None),
        ]

        await EmbeddedNote.insert_many(documents)

        assert len(EMBEDDER.calls) == 1
        assert EMBEDDER.calls[0][1] == ["alpha", "beta"]
        stored = {
            item.description: item
            for item in await EmbeddedNote.find_all().to_list()
        }
        assert stored["alpha"].embedding == [5.0, float(ord("a")), 0.0]
        assert stored["beta"].embedding == [4.0, float(ord("b")), 0.0]
        assert stored["preset"].embedding == [9.0, 9.0, 9.0]
        assert stored[None].embedding is None


async def test_insert_many_accepts_generator() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        await EmbeddedNote.insert_many(
            EmbeddedNote(description=text) for text in ("alpha", "beta")
        )

        assert len(EMBEDDER.calls) == 1
        assert EMBEDDER.calls[0][1] == ["alpha", "beta"]
        stored = {
            item.description: item
            for item in await EmbeddedNote.find_all().to_list()
        }
        assert set(stored) == {"alpha", "beta"}
        assert stored["alpha"].embedding == [5.0, float(ord("a")), 0.0]
        assert stored["beta"].embedding == [4.0, float(ord("b")), 0.0]


async def test_insert_many_respects_auto_embed_off() -> None:
    EMBEDDER.reset()
    async with init(ManualNote, skip_search_indexes=True):
        await ManualNote.insert_many([ManualNote(description="alpha")])

        assert EMBEDDER.calls == []


async def test_insert_many_embeds_before_writing_owners_or_links() -> None:
    EMBEDDER.reset()
    async with init(TopicTag, LinkedArticle, skip_search_indexes=True):
        pages = [
            LinkedArticle(description="one", tag=TopicTag(label="first")),
            LinkedArticle(description="two", tag=TopicTag(label="second")),
        ]
        EMBEDDER.broken = True
        with pytest.raises(RuntimeError, match="the embedder is down"):
            await LinkedArticle.insert_many(pages, link_rule=WriteRules.WRITE)
        assert (
            await LinkedArticle.get_pymongo_collection().count_documents({})
            == 0
        )
        assert await TopicTag.get_pymongo_collection().count_documents({}) == 0

        EMBEDDER.reset()
        await LinkedArticle.insert_many(pages, link_rule=WriteRules.WRITE)
        assert (
            await LinkedArticle.get_pymongo_collection().count_documents({})
            == 2
        )
        assert await TopicTag.get_pymongo_collection().count_documents({}) == 2
        assert len(EMBEDDER.calls) == 1


async def test_replace_many_embeds_changed_documents_in_one_call() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        first = await EmbeddedNote(description="one").insert()
        second = await EmbeddedNote(description="two").insert()
        third = await EmbeddedNote(description="three").insert()
        EMBEDDER.calls.clear()

        first.description = "updated one"
        second.description = "updated two"
        await EmbeddedNote.replace_many([first, second, third])

        assert len(EMBEDDER.calls) == 1
        assert EMBEDDER.calls[0][1] == ["updated one", "updated two"]
        stored = await EmbeddedNote.get(second.id)
        assert stored is not None
        assert stored.embedding == [11.0, float(ord("u")), 0.0]


async def test_updating_source_without_vector_warns() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()

        with pytest.warns(
            StaleEmbeddingWarning,
            match="changes 'description' but not 'embedding'",
        ):
            await EmbeddedNote.find(EmbeddedNote.id == doc.id).update(
                Set({EmbeddedNote.description: "changed directly"})
            )


async def test_instance_set_helper_warns_when_source_changes() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()

        with pytest.warns(
            StaleEmbeddingWarning,
            match="changes 'description' but not 'embedding'",
        ):
            await doc.set({EmbeddedNote.description: "changed"})


async def test_updating_source_and_vector_together_does_not_warn() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            await EmbeddedNote.find(EmbeddedNote.id == doc.id).update(
                Set(
                    {
                        EmbeddedNote.description: "changed",
                        EmbeddedNote.embedding: [1.0, 2.0, 3.0],
                    }
                )
            )


async def test_updating_unrelated_field_does_not_warn() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            await EmbeddedNote.find(EmbeddedNote.id == doc.id).update(
                Set({EmbeddedNote.note: "unrelated"})
            )


async def test_save_changes_does_not_warn() -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        doc = await EmbeddedNote(description="hello").insert()
        doc.description = "changed"

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            await doc.save_changes()


async def test_no_stale_warning_when_auto_embed_is_off() -> None:
    EMBEDDER.reset()
    async with init(ManualNote, skip_search_indexes=True):
        doc = await ManualNote(description="hello").insert()

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            await ManualNote.find(ManualNote.id == doc.id).update(
                Set({ManualNote.description: "changed"})
            )


SKIPS: dict[str, dict[str, Any]] = {
    "skip_actions": {"skip_actions": ["embed_vector_fields"]},
    "skip_actions_before": {"skip_actions": [Before]},
    "skip_actions_on": {"skip_actions_on": SkipActionsOn.OWNER},
}


async def _write_insert(**skip: Any) -> None:
    await EmbeddedNote(description="alpha").insert(**skip)


async def _write_insert_many(**skip: Any) -> None:
    await EmbeddedNote.insert_many([EmbeddedNote(description="alpha")], **skip)


async def _write_queued_insert(**skip: Any) -> None:
    writer = BulkWriter()
    await EmbeddedNote.insert_one(
        EmbeddedNote(description="alpha"), bulk_writer=writer, **skip
    )
    await writer.commit()


async def _write_replace_many(**skip: Any) -> None:
    docs = [
        await EmbeddedNote(description="alpha").insert(
            skip_actions=["embed_vector_fields"]
        )
        for _ in range(2)
    ]
    for doc in docs:
        doc.description = "beta"
    EMBEDDER.calls.clear()
    await EmbeddedNote.replace_many(docs, **skip)


WRITE_PATHS: dict[str, Callable[..., Awaitable[None]]] = {
    "insert": _write_insert,
    "insert_many": _write_insert_many,
    "queued_insert_one": _write_queued_insert,
    "replace_many": _write_replace_many,
}


@pytest.mark.parametrize("path", list(WRITE_PATHS))
async def test_embedding_runs_on_every_write_path_without_skip(
    path: str,
) -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        await WRITE_PATHS[path]()
        assert len(EMBEDDER.calls) == 1


@pytest.mark.parametrize("how", list(SKIPS))
@pytest.mark.parametrize("path", list(WRITE_PATHS))
async def test_skip_actions_disables_embedding_on_every_write_path(
    path: str, how: str
) -> None:
    EMBEDDER.reset()
    async with init(EmbeddedNote, skip_search_indexes=True):
        await WRITE_PATHS[path](**SKIPS[how])
        assert EMBEDDER.calls == []

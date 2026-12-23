"""VectorIndex definition, Settings registration, and Atlas Search index lifecycle."""

from typing import Annotated

import pytest

from beanie import Document
from beanie._odm.fields.vector import VectorIndex
from beanie._odm.utils.init.options import InitOptions
from beanie._odm.utils.init.search_indexes import SearchIndexSync
from beanie._odm.utils.init.server_info import ServerInfo
from beanie.exceptions import (
    SearchIndexConflictError,
    SearchIndexTimeoutError,
    SearchNotSupportedError,
)
from beanie.fields import Indexed
from beanie.testing import reset as reset_beanie
from tests.support.database import (
    init,
    init_on,
    require_atlas_search,
    require_plain_server,
    scratch_database,
)

pytestmark = pytest.mark.feature


class CatalogVector(Document):
    name: str
    category: str
    embedding: list[float]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="embedding_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["category"],
            )
        ]


class LifecycleVector(Document):
    embedding: list[float]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="lifecycle_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class IndexedVector(Document):
    name: Annotated[str, Indexed()]
    embedding: list[float]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="combo_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class WaitableVector(Document):
    embedding: list[float]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="wait_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class ConflictVectorOriginal(Document):
    embedding: list[float]

    class Settings:
        name = "vector_conflict_collection"
        search_indexes = [
            VectorIndex(
                name="conflict_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class ConflictVectorChanged(Document):
    embedding: list[float]

    class Settings:
        name = "vector_conflict_collection"
        search_indexes = [
            VectorIndex(
                name="conflict_index",
                path="embedding",
                dimensions=8,
                similarity="cosine",
            )
        ]


class DropVectorWithIndex(Document):
    embedding: list[float]

    class Settings:
        name = "vector_drop_collection"
        search_indexes = [
            VectorIndex(
                name="to_be_dropped",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class DropVectorWithoutIndex(Document):
    embedding: list[float]

    class Settings:
        name = "vector_drop_collection"
        search_indexes = []


def test_vector_index_build_definition() -> None:
    index = VectorIndex(
        name="embedding_index",
        path="embedding",
        dimensions=1536,
        similarity="cosine",
        filters=["category", "price"],
    )
    assert index.build_definition() == {
        "fields": [
            {
                "type": "vector",
                "path": "embedding",
                "numDimensions": 1536,
                "similarity": "cosine",
            },
            {"type": "filter", "path": "category"},
            {"type": "filter", "path": "price"},
        ]
    }


def test_vector_index_build_definition_no_filters() -> None:
    index = VectorIndex(
        name="embedding_index",
        path="embedding",
        dimensions=3,
        similarity="euclidean",
    )
    assert index.build_definition() == {
        "fields": [
            {
                "type": "vector",
                "path": "embedding",
                "numDimensions": 3,
                "similarity": "euclidean",
            }
        ]
    }


async def test_document_settings_search_indexes() -> None:
    async with init(CatalogVector, skip_search_indexes=True):
        settings = CatalogVector.beanie_model.settings
        assert list(settings.search_indexes) == [
            VectorIndex(
                name="embedding_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["category"],
            )
        ]


async def test_init_search_indexes_not_supported_on_plain_server() -> None:
    await require_plain_server()
    with pytest.raises(
        SearchNotSupportedError, match="Atlas Search"
    ) as caught:
        async with init(LifecycleVector):
            pass
    assert caught.value.beanie_hint


@pytest.mark.atlas
async def test_init_search_indexes_creates_missing_and_is_idempotent() -> None:
    await require_atlas_search()
    async with scratch_database("vec_create") as database:
        await init_on(database, LifecycleVector)

        collection = LifecycleVector.get_pymongo_collection()
        indexes = {
            index["name"]: index
            async for index in await collection.list_search_indexes()
        }
        assert indexes["lifecycle_index"]["latestDefinition"] == (
            LifecycleVector.beanie_model.settings.search_indexes[
                0
            ].build_definition()
        )

        # Re-running against the same unchanged declaration is a no-op.
        await init_on(database, LifecycleVector)


@pytest.mark.atlas
async def test_init_search_indexes_new_collection_with_regular_index() -> None:
    await require_atlas_search()
    async with init(IndexedVector):
        collection = IndexedVector.get_pymongo_collection()
        names = {
            index["name"]
            async for index in await collection.list_search_indexes()
        }
        assert "combo_index" in names


@pytest.mark.atlas
async def test_init_search_indexes_definition_conflict() -> None:
    await require_atlas_search()
    async with scratch_database("vec_conflict") as database:
        await init_on(database, ConflictVectorOriginal)
        reset_beanie()
        with pytest.raises(
            SearchIndexConflictError, match="conflict_index"
        ) as caught:
            await init_on(database, ConflictVectorChanged)
        assert caught.value.beanie_hint


@pytest.mark.atlas
async def test_init_search_indexes_dropping() -> None:
    await require_atlas_search()
    async with scratch_database("vec_drop") as database:
        await init_on(database, DropVectorWithIndex)
        reset_beanie()
        await init_on(
            database, DropVectorWithoutIndex, allow_index_dropping=True
        )

        collection = DropVectorWithoutIndex.get_pymongo_collection()
        names = {
            index["name"]
            async for index in await collection.list_search_indexes()
        }
        assert "to_be_dropped" not in names


@pytest.mark.atlas
async def test_init_search_indexes_wait_for_queryable() -> None:
    await require_atlas_search()
    async with init(
        WaitableVector,
        wait_for_search_indexes=True,
        search_index_timeout=60.0,
    ):
        collection = WaitableVector.get_pymongo_collection()
        indexes = {
            index["name"]: index
            async for index in await collection.list_search_indexes()
        }
        assert indexes["wait_index"]["queryable"] is True


@pytest.mark.atlas
async def test_wait_for_search_indexes_timeout() -> None:
    await require_atlas_search()
    async with scratch_database("vec_timeout") as database:
        sync = SearchIndexSync(
            database=database,
            options=InitOptions(
                wait_for_search_indexes=True,
                search_index_poll_interval=0.01,
                search_index_timeout=0.05,
            ),
            server_info=ServerInfo(),
        )
        collection = database.get_collection("vector_wait_timeout_probe")
        with pytest.raises(
            SearchIndexTimeoutError, match="an_index_that_will_never_exist"
        ) as caught:
            await sync.wait(collection, {"an_index_that_will_never_exist"})
        assert caught.value.beanie_hint

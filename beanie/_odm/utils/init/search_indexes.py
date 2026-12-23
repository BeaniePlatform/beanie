"""The Atlas Search indexes of one collection, reconciled with the server."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Any

from pymongo.errors import CollectionInvalid, OperationFailure
from pymongo.operations import SearchIndexModel

from beanie._odm.fields import AutoEmbedIndex, SearchIndex, VectorIndex
from beanie._odm.utils.init.options import InitOptions
from beanie._odm.utils.init.server_info import ServerInfo
from beanie.exceptions import (
    ModelError,
    SearchIndexConflictError,
    SearchIndexTimeoutError,
    SearchNotSupportedError,
)

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase


class SearchIndexSync:
    """Makes the declared `Settings.search_indexes` of a class in one
    database and waits until they can be queried when asked to."""

    def __init__(
        self,
        database: AsyncDatabase,
        options: InitOptions,
        server_info: ServerInfo,
    ) -> None:
        self.database = database
        self.options = options
        self.server_info = server_info

    async def reconcile(
        self, cls: Any, allow_index_dropping: bool = False
    ) -> None:
        """
        Async Atlas Search index initializer: reconciles the declared
        `Settings.search_indexes` - `SearchIndex` (full-text) and
        `VectorIndex` entries, which MongoDB keeps in one namespace of
        index names per collection.
        """
        document_settings = cls.beanie_model.settings
        declared = document_settings.search_indexes
        # Nothing declared and no dropping requested: nothing to reconcile,
        # so skip without ever touching Atlas-only commands. A Document that
        # doesn't use Atlas Search must never need it to start up.
        if not declared and not allow_index_dropping:
            return

        declared_names = [index.name for index in declared]
        if len(declared_names) != len(set(declared_names)):
            raise ModelError(
                f"Collection '{document_settings.name}' declares the same "
                "name more than once in Settings.search_indexes; Atlas "
                "Search index names must be unique per collection.",
                hint="Give each index in Settings.search_indexes its own name.",
            )

        collection = self.database[document_settings.name]

        try:
            existing = {
                index["name"]: index
                async for index in await collection.list_search_indexes()
            }
        except OperationFailure as e:
            if not declared:
                # Nothing declared here - this was only an opportunistic
                # orphan-cleanup check (allow_index_dropping=True), not a
                # real request for Atlas Search, so a server that can't do
                # it simply has nothing to clean up.
                return
            raise SearchNotSupportedError(
                f"Collection '{document_settings.name}' declares "
                "Settings.search_indexes, but the server does not support "
                "Atlas Search (requires a MongoDB Atlas cluster, or "
                "mongodb-atlas-local for development). "
                f"Underlying error: {e}",
                hint="Use a MongoDB Atlas cluster or mongodb-atlas-local, or remove search_indexes from the Settings.",
            ) from e

        to_create: list[SearchIndex | VectorIndex | AutoEmbedIndex] = []
        for index in declared:
            current = existing.get(index.name)
            if current is None:
                to_create.append(index)
            elif not index.matches(current["latestDefinition"]):
                raise SearchIndexConflictError(
                    f"Atlas Search index '{index.name}' on collection "
                    f"'{document_settings.name}' already exists with a "
                    "different definition. Atlas Search index rebuilds are "
                    "async and costly, so Beanie will not update it "
                    "automatically - drop and recreate it manually (e.g. via "
                    "collection.drop_search_index/create_search_index) if "
                    "the change is intentional.",
                    hint="Drop the index and let Beanie create it again, or change the declared definition to the stored one.",
                )

        # delete Atlas Search indexes
        # search indexes go only when the caller allowed index dropping
        if allow_index_dropping:
            for name in existing:
                if name not in declared_names:
                    await collection.drop_search_index(name)

        if to_create:
            # create_search_index(es) requires the namespace to already
            # exist, unlike create_indexes which creates it implicitly - and
            # since init_indexes may have just created it implicitly (this
            # runs concurrently with init_indexes, see init_document) without
            # updating server_info.existing_collections, "already exists"
            # from here is expected, not an error
            if (
                document_settings.name
                not in self.server_info.existing_collections
            ):
                with contextlib.suppress(CollectionInvalid):
                    await self.database.create_collection(
                        document_settings.name
                    )

            await collection.create_search_indexes(
                [
                    SearchIndexModel(
                        definition=index.build_definition(),
                        name=index.name,
                        type=index.index_type,
                    )
                    for index in to_create
                ]
            )

        if self.options.wait_for_search_indexes and declared_names:
            await self.wait(collection, set(declared_names))

    async def wait(self, collection: Any, names: set[str]) -> None:
        deadline = time.monotonic() + self.options.search_index_timeout
        while True:
            current = {
                index["name"]: index
                async for index in await collection.list_search_indexes()
            }
            if all(current.get(name, {}).get("queryable") for name in names):
                return
            if time.monotonic() >= deadline:
                raise SearchIndexTimeoutError(
                    f"Timed out after {self.options.search_index_timeout}s waiting "
                    f"for search indexes {sorted(names)} to become queryable "
                    f"on collection '{collection.name}'.",
                    hint="Raise search_index_timeout in init_beanie, or look at the index in Atlas.",
                )
            await asyncio.sleep(self.options.search_index_poll_interval)

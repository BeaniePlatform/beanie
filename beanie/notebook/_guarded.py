"""
Model-level read-only collection guard for notebook cells.

`GuardedCollection` wraps a model's driver collection so reads go through the
`Guard` (the collection, and every collection a pipeline joins) and writes or
commands are refused in words. This is a fence for people who use the notebook
as meant. A cell can still make its own client; for people you do not trust,
give the notebook a database login that can only read what they may.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pymongo.asynchronous.collection import AsyncCollection

from beanie._pipeline import WRITE_STAGES as _WRITE_STAGES
from beanie.exceptions import NotebookError
from beanie.notebook._guard import Guard

# What a guarded collection hands on to the driver as it is: the reads that
# name no other collection. `aggregate` has its own check.
_COLLECTION_READS = (
    "find",
    "find_one",
    "count_documents",
    "estimated_document_count",
    "distinct",
    "index_information",
    "list_indexes",
)
# What says how the collection is read, not what it holds: no check, no record.
_COLLECTION_FACTS = (
    "name",
    "full_name",
    "codec_options",
    "read_preference",
    "read_concern",
)


def _read_only(what: str) -> NotebookError:
    return NotebookError(
        f"{what} is not offered: this notebook is read only",
        "guard",
        hint="Read with find, aggregate, count_documents or distinct; "
        "change data with your application.",
    )


class GuardedCollection:
    """A collection that reads only, through the guard."""

    def __init__(self, collection: AsyncCollection[Any], guard: Guard) -> None:
        self._collection = collection
        self._guard = guard

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in _COLLECTION_FACTS:
            return getattr(self._collection, name)
        if name in _COLLECTION_READS:
            self._guard.check(self._collection.name)
            return getattr(self._collection, name)
        raise _read_only(f"{name} on a collection")

    def with_options(self, *args: Any, **kwargs: Any) -> GuardedCollection:
        """The same collection with other driver options, still guarded."""
        return GuardedCollection(
            self._collection.with_options(*args, **kwargs), self._guard
        )

    async def aggregate(
        self, pipeline: list[dict[str, Any]], *args: Any, **kwargs: Any
    ) -> Any:
        """Run a pipeline that reads: every collection it joins is checked,
        and `$out` and `$merge` are refused."""
        for stage in pipeline:
            if not isinstance(stage, Mapping):
                raise NotebookError(
                    f"a stage of a pipeline must be an object, not "
                    f"{type(stage).__name__}",
                    "guard",
                    hint="Write each stage as an object, for example "
                    "{'$match': {...}}.",
                )
            if any(key in stage for key in _WRITE_STAGES):
                raise _read_only("a pipeline that writes ($out or $merge)")
        self._guard.check_pipeline(self._collection.name, pipeline)
        return await self._collection.aggregate(pipeline, *args, **kwargs)


def fence_models(models: Iterable[type[Any]], guard: Guard) -> None:
    """Put every model behind the guard: the collection a model reads and
    writes through becomes a guarded collection, so `find`, `.raw()`,
    `aggregate` and `Frame` of a model answer to the notebook rights guard.
    The models must be set up already (`init_beanie`)."""
    for model in models:
        settings = model.beanie_model.settings
        collection = settings.attached_collection
        if collection is not None:
            settings.bind_collection(GuardedCollection(collection, guard))

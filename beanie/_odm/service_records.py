"""
The Beanie Documents of the stores that the platform keeps in the service
database (the journal, the chats, ...), one collection for each store.

A Document class is bound to a database by `init_beanie`, so two databases
must not share one class. A `ServiceRecords` makes one class for each
service name and database of ONE store, keeps the last few, and binds a class
the first time it is asked for (binding makes no collection and no index).
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError
from pymongo import IndexModel
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import PyMongoError

from beanie._odm import process_state
from beanie._odm.utils.error_text import database_error_text
from beanie._odm.utils.init import init_beanie
from beanie.documents import Document
from beanie.exceptions import AccessError

_KEPT = 16
R = TypeVar("R", bound=Document)


@dataclass
class _Slot(Generic[R]):
    database: Any
    record: type[R]
    bound: bool = False


class ServiceRecords(Generic[R]):
    """The classes of one store, for each service name and database. A
    database is told apart by identity: two clients of the same address are
    equal to the driver, but each is bound to its own event loop."""

    def __init__(
        self,
        state_name: str,
        make: Callable[[str], type[R]],
    ) -> None:
        """`state_name` is the name this state is registered under in
        `process_state` ("path/of/module.py:name"); `make(service)` makes the
        class of a service."""
        self._make = make
        self._slots: OrderedDict[tuple[str, int], _Slot[R]] = OrderedDict()
        process_state.register(state_name, self._slots.clear, self._forget)

    def _forget(self, classes: set[type]) -> None:
        """`InitResult.close()` gives back these classes: they are not kept."""
        for key, slot in list(self._slots.items()):
            if slot.record in classes:
                del self._slots[key]

    def _slot(self, service: str, database: Any) -> _Slot[R]:
        key = (service, id(database))
        found = self._slots.get(key)
        if found is None:
            found = _Slot(database, self._make(service))
            self._slots[key] = found
            while len(self._slots) > _KEPT:
                self._slots.popitem(last=False)
        else:
            self._slots.move_to_end(key)
        return found

    def record_for(self, service: str, database: Any) -> type[R]:
        """The class of the service in the database; the last 16 pairs are
        kept."""
        return self._slot(service, database).record

    async def bound(self, service: str, database: Any) -> type[R]:
        """The class of the service, bound to the database. The collection
        and its indexes are not made: the code that owns the store does it."""
        slot = self._slot(service, database)
        if not slot.bound:
            await init_beanie(
                database=database,
                document_models=[slot.record],
                skip_indexes=True,
                skip_search_indexes=True,
            )
            slot.bound = True
        return slot.record


def ttl_index(name: str) -> IndexModel:
    """The index that makes the database remove a row once its `expires` time
    is past."""
    return IndexModel([("expires", 1)], expireAfterSeconds=0, name=name)


def unique_index(field: str) -> IndexModel:
    """The index that lets a store hold one row for each value of `field`."""
    return IndexModel([(field, 1)], unique=True, name=f"{field}_unique")


M = TypeVar("M", bound=BaseModel)


def stored_row(
    model: type[M], doc: Mapping[str, Any] | None, log: logging.Logger
) -> M | None:
    """What a stored row holds, read with `model` (the part of the row
    without its `_id`), or None when there is no row or it is not of the
    format of `model`. A row that is not of the format is logged by its id
    only (the content may be private); reading never writes."""
    if doc is None:
        return None
    try:
        return model.model_validate(
            {key: value for key, value in doc.items() if key != "_id"}
        )
    except ValidationError:
        log.warning(
            "a stored row is skipped, it is not of its format: %s",
            doc.get("_id"),
        )
        return None


async def make_index(
    collection: AsyncCollection[Any],
    index: IndexModel,
    *,
    what: str,
    hint: str,
) -> None:
    """Make an index a rule of the store depends on, or say why it cannot be
    made: `AccessError` with `hint`, the driver error as its `__cause__`."""
    try:
        await collection.create_indexes([index])
    except PyMongoError as error:
        raise AccessError(
            f"{what} could not make its index: " + database_error_text(error),
            hint=hint,
        ) from error


async def make_indexes(
    collection: AsyncCollection[Any],
    indexes: Sequence[IndexModel],
    *,
    what: str,
    hint: str,
) -> None:
    """`make_index` for each of the indexes of a store."""
    for index in indexes:
        await make_index(collection, index, what=what, hint=hint)

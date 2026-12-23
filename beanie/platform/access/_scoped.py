"""The one way the platform reads the rows of a model: `Model.find` in the
database of a service, with the rows of the whole class family."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pymongo.asynchronous.database import AsyncDatabase

from beanie.database import Database

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany
    from beanie.documents import Document


def scoped_find(
    database: AsyncDatabase[Any],
    model: type[Document],
    filter: Mapping[str, Any],
    *,
    with_deleted: bool,
    **options: Any,
) -> FindMany[Any]:
    """`model.find(filter)` in `database` (the query remembers it, wherever it
    is awaited). The query takes the children of a class family too; a row of
    a class that no model of the family knows is not shown. `options` are the
    options of a find (`max_time_ms`, `ignore_cache`, ...)."""
    with Database(database):
        return model.find(
            filter,
            with_deleted=with_deleted,
            with_children=True,
            **options,
        )

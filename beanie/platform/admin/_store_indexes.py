"""The indexes of the stores that the panel keeps in the service database."""

from __future__ import annotations

from typing import Any

from pymongo import IndexModel

from beanie._odm.service_records import make_indexes


async def make_store_indexes(
    collection: Any, indexes: list[IndexModel], *, what: str, name: str
) -> None:
    """Make the indexes of the store `what` kept in the collection `name`,
    or say that the database user needs the right to do it."""
    await make_indexes(
        collection,
        indexes,
        what=what,
        hint=f"The database user needs the createIndex privilege on {name}, "
        "or somebody with that right starts the panel once.",
    )

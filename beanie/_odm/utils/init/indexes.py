"""The regular indexes of one collection, reconciled with the server."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pymongo.errors import OperationFailure

from beanie._odm.fields import IndexModelField
from beanie._odm.fields.indexed import (
    server_index_blocks,
    server_index_matches,
)
from beanie._odm.utils.driver_errors import refused
from beanie.exceptions import ExternalError

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase


# the refusals of the server while indexes are made, by code, and what to do
_REFUSALS = {
    85: "the database holds an index on the same keys under another name",
    86: "the database holds an index with the same name and other options",
    11000: "the data holds the same value twice",
}
_REPLACE_HINT = (
    "Run init_beanie(..., allow_index_dropping=True) once to replace the "
    "index, or remove the index in the database."
)
_DUPLICATE_HINT = (
    "Change or remove the documents that repeat the value, or make the "
    "index not unique."
)


def _refusal_of(
    error: OperationFailure, collection_name: str, names: list[str]
) -> ExternalError | None:
    """The refusal of the server for the indexes `names` as an error with
    the reason and what to do, or None when the code is not one of those that
    index creation is known to give. The text holds no value of the data."""
    reason = _REFUSALS.get(error.code) if error.code is not None else None
    if reason is None:
        return None
    duplicate = error.code == 11000
    return refused(
        error,
        f"the indexes {names} of the collection '{collection_name}' cannot "
        f"be created: {reason} (code {error.code})",
        hint=_DUPLICATE_HINT if duplicate else _REPLACE_HINT,
        code="index_duplicate_key" if duplicate else "index_conflict",
    )


class IndexSync:
    """Makes the declared indexes of a collection and, when dropping is
    allowed, removes the ones nobody declares."""

    def __init__(self, database: AsyncDatabase) -> None:
        self.database = database

    async def sync(
        self,
        collection_name: str,
        own: list[Any],
        everyone: list[Any],
        allow_index_dropping: bool,
    ) -> None:
        """`own`: the indexes of the class being set up; `everyone`: the
        indexes of every class that shares the collection."""
        if not own and not allow_index_dropping:
            return
        collection = self.database[collection_name]
        existing = await collection.index_information()
        existing.pop("_id_", None)
        missing = [
            index
            for index in own
            if not any(
                server_index_matches(index.index.document, name, details)
                for name, details in existing.items()
            )
        ]
        in_the_way = [
            name
            for name, details in existing.items()
            if any(
                server_index_blocks(index.index.document, name, details)
                and not server_index_matches(
                    index.index.document, name, details
                )
                for index in missing
            )
        ]
        if allow_index_dropping:
            for name in in_the_way:
                await collection.drop_index(name)
        if missing:
            try:
                await collection.create_indexes(
                    IndexModelField.list_to_index_model(missing)
                )
            except OperationFailure as error:
                refusal = _refusal_of(
                    error, collection_name, [index.name for index in missing]
                )
                if refusal is None:
                    raise
                raise refusal from error
        if allow_index_dropping:
            for name, details in existing.items():
                declared = any(
                    server_index_matches(index.index.document, name, details)
                    for index in everyone
                )
                if not declared and name not in in_the_way:
                    await collection.drop_index(name)

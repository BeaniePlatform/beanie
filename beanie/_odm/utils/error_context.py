"""Fill the place of an error: database, collection, document_id, field.
Only names and ids go in, never a value of a field."""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any, TypeVar
from uuid import UUID

from bson import ObjectId
from pymongo.errors import PyMongoError

from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    ViewNotInitializedError,
)

# an id that is a document of fields (a compound id) holds values: it is left
# out, the error says only that the id is not a plain one
_PLAIN_IDS = (str, int, ObjectId, UUID)

E = TypeVar("E", bound=BaseException)


@contextmanager
def in_database(name: str | None) -> Iterator[None]:
    """An error of Beanie (a driver error is wrapped into one) raised inside the block gets the
    database `name` (when it is known): the errors of init_beanie before any
    class is bound, and of add_database."""
    try:
        yield
    except (BeanieError, PyMongoError) as error:
        with_place(error, database_name=name)
        raise


def with_place(
    error: E,
    *,
    model: Any = None,
    database: Any = None,
    document_id: Any = None,
    field: str | None = None,
    database_name: str | None = None,
) -> E:
    """Set the place on `error` (a `BeanieError`, also a wrapped driver
    error) from the class `model` of a document: the name of its collection
    and of the database it is bound to. A name that is known already is left
    as it is. `database_name` is the database when the class is not bound
    yet (an error of init). Returns the same error."""
    collection = None
    found_database = database_name
    if model is not None:
        # a class that is not set up has no place; the place must never
        # replace the error that is being reported. Any other exception is a
        # bug and is not hidden.
        with suppress(CollectionNotInitializedError, ViewNotInitializedError):
            driver_collection = model.get_pymongo_collection(database)
            collection = driver_collection.name
            found_database = driver_collection.full_name.partition(".")[0]
    placed: Any = error
    if collection is not None and getattr(placed, "collection", None) is None:
        with suppress(AttributeError):
            placed.collection = collection
    if (
        found_database is not None
        and getattr(placed, "database", None) is None
    ):
        with suppress(AttributeError):
            placed.database = found_database
    if (
        isinstance(document_id, _PLAIN_IDS)
        and getattr(placed, "document_id", None) is None
    ):
        with suppress(AttributeError):
            placed.document_id = document_id
    if field is not None and getattr(placed, "field", None) is None:
        with suppress(AttributeError):
            placed.field = field
    return error

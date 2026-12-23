from collections.abc import Awaitable, Coroutine
from typing import Any, TypeVar

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.cache import invalidating
from beanie._odm.database_context import (
    collection_of,
    database_to_remember,
    same_database,
)
from beanie._odm.queries.chain import ImmutableQuery
from beanie._odm.row_gateway import RowGateway
from beanie.exceptions import QueryError

T = TypeVar("T")
Q = TypeVar("Q", bound="DatabaseQueryInterface")


class DatabaseQueryInterface(ImmutableQuery):
    """
    A query remembers the database it was created in: the one of the
    active `Database` block, in a process that uses more than one database
    also the default one. It runs there, wherever it is awaited.
    """

    document_model: Any

    def _remember_database(self) -> None:
        # only a query that is being made calls this, in its `__init__`,
        # before anyone else holds it
        self.spec = self.spec.replace(
            database=database_to_remember(self.document_model)
        )

    def _in_database(self: Q, database: AsyncDatabase | None) -> Q:
        """This query, made for `database` (an explicit choice, whatever block
        is open). Without a database it stays as it is."""
        if database is None:
            return self
        return self._with_spec(self.spec.replace(database=database))

    def remembered_database(self) -> AsyncDatabase | None:
        """The database this query was made for, or None."""
        return self._database

    def database_model(self) -> Any:
        """The model class whose default database is the fallback."""
        return self.document_model

    def __getstate__(self) -> dict[str, Any]:
        # A database cannot be pickled: a revived query has none and falls
        # back to the default database of its class.
        if self.spec.session is not None:
            raise QueryError(
                "a query that has a session cannot be pickled: the session "
                "belongs to this process. Make the query again, with the "
                "session, where it runs.",
                hint="Make the query again, with the session, where it runs.",
            )
        state = dict(vars(self))
        state["spec"] = self.spec.replace(database=None)
        return state

    def is_same_database(self, other: Any) -> bool:
        """
        Whether `other` (a document or a query) uses the same database as
        this query: the same client and the same database name.
        """
        return same_database(self, other)

    def _hand_database_to(self, query: Q) -> Q:
        """The database of this query goes to a query made from it (an
        update or a delete made by a find): one database for the chain."""
        return query._with_spec(query.spec.replace(database=self._database))

    def _collection(self) -> AsyncCollection:
        return collection_of(self.document_model, self._database)

    @property
    def _gateway(self) -> RowGateway:
        """The row gateway of this query: its model and database."""
        return RowGateway(self.document_model, self._database)

    def _invalidating(self, write: Awaitable[T]) -> Coroutine[Any, Any, T]:
        """Run a write of this query, then invalidate the cached results."""
        return invalidating(self.document_model, write, self._database)

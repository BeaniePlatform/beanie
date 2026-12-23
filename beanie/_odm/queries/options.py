from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.queries.spec import QuerySpec


class SpecFieldsInterface:
    """The read side of the spec of a query, for the fields that the code and
    the tests read as `query.<name>`: the session, the database and the extra
    driver arguments. The one place for these accessors; a field that has no
    reader today is read as `query.spec.<field>`, with no accessor. A field
    changes only by replacing the spec (`set_session`, `find`, ...), never in
    place.
    """

    spec: QuerySpec

    @property
    def session(self) -> AsyncClientSession | None:
        """The client session the query runs in, or None."""
        return self.spec.session

    @property
    def _database(self) -> AsyncDatabase | None:
        return self.spec.database

    @property
    def pymongo_kwargs(self) -> Mapping[str, Any]:
        return self.spec.pymongo_kwargs


class ReadSpecFieldsInterface(SpecFieldsInterface):
    """The same for a read: the cache and the model of the results."""

    @property
    def ignore_cache(self) -> bool:
        return self.spec.ignore_cache

    @property
    def projection_model(self) -> type[BaseModel] | None:
        return self.spec.projection_model

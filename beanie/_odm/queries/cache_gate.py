"""The one gate to the query cache of a read query.

FindMany, FindOne and AggregationQuery read and write the cache of their
document the same way: when the model has a cache, `ignore_cache` is not set
and the query has no session, the entry under the key of the query is read
before the query runs and written after it. A query builds a `CacheGate` for
its run and asks it, so the rule is in one place.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from beanie._odm.cache import (
    CacheBackend,
    CacheRead,
    LRUCache,
    backend_of,
    scope_of,
)
from beanie._odm.utils.projection import get_projection

if TYPE_CHECKING:
    from pymongo.asynchronous.client_session import AsyncClientSession
    from pymongo.asynchronous.database import AsyncDatabase

    from beanie._odm.queries.spec import QuerySpec
    from beanie.documents import Document


def read_cache_key(
    kind: str,
    spec: "QuerySpec",
    *,
    filter_query: Any,
    projection_model: type[BaseModel] | None,
    pipeline: Any = None,
) -> str:
    """The key of a read query in the cache of its document:
    the ONE place that makes it, for FindOne, FindMany and the aggregation.

    The key holds the whole spec but the fields that tell whether the cache
    is used (`session`, `ignore_cache`) or where it lives (`database`): the
    cut, the links and how deep they go, the rows marked deleted, the driver
    arguments (collation, hint, ...) and the search source. A
    test makes a decision for every field of `QuerySpec`.

    :param kind: the kind of query, so that two kinds never share a key
    :param spec: what the query asks for
    :param filter_query: the filter that is sent to the server, with the
        rules of the model
    :param projection_model: the model the rows are shaped into, or None
    :param pipeline: the stages of an aggregation
    :return: the key
    """
    source = spec.source
    return LRUCache.create_key(
        {
            "type": kind,
            "filter": filter_query,
            "pipeline": pipeline,
            "projection_model": projection_model,
            "projection": get_projection(projection_model)
            if projection_model
            else None,
            "raw": spec.raw,
            "raw_projection": sorted(spec.raw_projection.items())
            if spec.raw_projection is not None
            else None,
            "on_error": spec.on_error.value,
            **spec.cut.cache_key_parts(),
            "deleted": spec.scope.deleted,
            "links": (
                spec.fetch_links,
                spec.nesting_depth,
                sorted((spec.nesting_depths_per_field or {}).items()),
            ),
            "kwargs": sorted(
                spec.pymongo_kwargs.items(), key=lambda item: item[0]
            ),
            # a query text is keyed by the text, never by the vector it
            # turns into, so the key is the same before and after embedding
            "search": [None, None]
            if source is None
            else source.cache_key_parts(),
        }
    )


class CacheGate:
    """The cache of one query: the rule of when it is used, the key, the
    read and the write.

    :param document_model: the document whose cache is used
    :param database: the database the query was built for, or None
    :param key: gives the key of the query (it is made only when the cache
        is used)
    :param ignore_cache: the query reads from the database whatever is cached
    :param session: the session of the query, or None
    """

    __slots__ = ("_database", "_ignore_cache", "_key", "_model", "_session")

    def __init__(
        self,
        document_model: "type[Document]",
        database: "AsyncDatabase | None",
        key: Callable[[], str],
        *,
        ignore_cache: bool,
        session: "AsyncClientSession | None",
    ) -> None:
        self._model = document_model
        self._database = database
        self._key = key
        self._ignore_cache = ignore_cache
        self._session = session

    @property
    def _backend(self) -> CacheBackend | None:
        """The backend the query reads and writes, or None when it must not
        use one. The registry of the backends is the one place that tells
        whether the document has a cache. A query with a session does not
        use it: a transaction sees its own uncommitted writes, and what it
        reads must not be shared."""
        if self._ignore_cache or self._session is not None:
            return None
        return backend_of(self._model)

    @property
    def usable(self) -> bool:
        """Whether the query may read from and write to the cache of its
        document."""
        return self._backend is not None

    @property
    def key(self) -> str:
        """The key of the query."""
        return self._key()

    async def get(self) -> CacheRead | None:
        """The entry of the query and the version of the cache that was
        read, or None when the cache is not used."""
        backend = self._backend
        if backend is None:
            return None
        scope = scope_of(self._model, backend, self._database)
        return await backend.get(scope, self.key)

    async def set(self, data: Any, version: Any) -> None:
        """Keep `data` as the entry of the query, with the version that
        `get` read; nothing when the cache is not used."""
        backend = self._backend
        if backend is None:
            return
        scope = scope_of(self._model, backend, self._database)
        await backend.set(scope, self.key, data, version)

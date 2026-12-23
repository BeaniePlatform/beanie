import collections
import contextlib
import copy
import datetime
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Iterable
from datetime import timedelta
from typing import Any, NamedTuple, Protocol, TypeVar, runtime_checkable

import bson
from bson import CodecOptions
from bson.errors import BSONError
from pydantic import BaseModel, Field

from beanie._odm import process_state
from beanie._odm.database_context import resolve_database, works_in_database
from beanie._odm.utils.class_cache import ClassCache
from beanie._odm.utils.driver_errors import DRIVER_CALL_ERRORS, reraise
from beanie._odm.utils.error_context import with_place
from beanie._time import utcnow
from beanie.exceptions import (
    CacheBackendError,
    CacheError,
    CollectionNotInitializedError,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

_BSON = "bson"
_COPY = "copy"


class CachedItem(BaseModel):
    timestamp: datetime.datetime = Field(default_factory=utcnow)
    value: Any
    version: Any


class CacheRead(NamedTuple):
    """
    What `CacheBackend.get` returns: the stored result, or None on a miss,
    and the current version of the scope. The version is read before the
    query goes to MongoDB and handed back to `set`, so a slow query that
    started before a write cannot store its old data as fresh.
    """

    value: Any | None
    version: Any


@runtime_checkable
class CacheBackend(Protocol):
    """
    What a query result cache must provide. A scope is one collection of one
    database ("shop.products"): a write through Beanie calls
    `invalidate(scope)`, and every result stored before that is no longer
    returned.

    `async` on all methods even though the bundled `LRUCache` never actually
    awaits anything itself - a network-backed implementation (Redis,
    Memcached, Valkey) fundamentally needs to, and a sync interface would
    force it to block the event loop or bridge threads to avoid that. Pick
    one implementation per `Document`/`View` (`Settings.cache_backend`,
    falling back to `LRUCache` when unset) rather than mixing sync and
    async cache implementations behind one interface.

    `get` returns the stored value only if it was stored under the version
    that is current now. `set` stores a value under the version `get` gave.
    A backend does not need to compare versions in `set`: an entry stored
    under an old version is simply never returned. `invalidate` makes the
    version of the scope a new one that has never been used before.
    """

    async def get(self, scope: str, key: str) -> CacheRead: ...

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None: ...

    async def invalidate(self, scope: str) -> None: ...

    def bind_codec_options(self, scope: str, options: CodecOptions) -> None:
        """
        Beanie tells the backend the BSON options of the client a scope comes
        from, every time the scope is used (the database of a scope can be
        another one with another client). A backend that stores BSON encodes
        and decodes the scope with them, so a hit equals a miss (time zones,
        UUID representation). The default does nothing: override it only if
        the backend stores BSON.
        """
        return None

    async def close(self) -> None:
        """
        Release what the backend holds (a connection pool). The default does
        nothing. Beanie does not call it: the owner of the client does.
        """
        return None


# The public members of CacheBackend, read from the protocol itself: the check
# of a backend at init names the ones it lacks.
BACKEND_MEMBERS = tuple(
    name
    for name, value in vars(CacheBackend).items()
    if callable(value) and not name.startswith("_")
)


def check_backend(backend: Any) -> None:
    """
    Refuse the backend of a model that has not all the members of
    `CacheBackend`, naming the members it lacks: a missing
    `bind_codec_options` would otherwise give a backend the default BSON
    options without a word (a hit that differs from a miss). None is the
    default backend and passes.
    """
    if backend is None or isinstance(backend, CacheBackend):
        return
    missing = [m for m in BACKEND_MEMBERS if not hasattr(backend, m)]
    raise CacheError(
        f"{type(backend).__name__} is not a CacheBackend: it has no "
        f"{', '.join(missing)}",
        hint="Subclass CacheBackend and write get, set and invalidate; "
        "bind_codec_options and close then have a default.",
    )


class LRUCache(CacheBackend):
    """
    The default cache: results in the memory of the process, the least
    recently used one is dropped when the cache is full.

    What the cache stores is never the object a caller holds. A result that
    is a document or a list of documents is kept as BSON and decoded again on
    every read, so a caller can change what it got, on a miss and on a hit,
    without changing the cache. That costs about 0.6 ms for 1000 documents,
    a deep copy would cost ten times that. Any other value (a parsed model
    of a `fetch_links` query) is kept as a deep copy.
    """

    # How many `database.collection` scopes keep a version and codec options.
    # A process with thousands of tenant databases would grow them for ever.
    _MAX_SCOPES: int = 4096

    def __init__(
        self,
        capacity: int,
        expiration_time: timedelta,
        codec_options: CodecOptions | None = None,
    ):
        self.capacity: int = capacity
        self.expiration_time: timedelta = expiration_time
        self.cache: collections.OrderedDict = collections.OrderedDict()
        # The version of a scope grows with every write to it. When one is
        # forgotten (see `_MAX_SCOPES`) the epoch grows: a version is the pair
        # (epoch, number), so what was read or stored before is stale.
        self._versions: collections.OrderedDict[str, int] = (
            collections.OrderedDict()
        )
        self._epoch = 0
        # The options of the collection the results come from, so a result
        # that goes through BSON comes out as the driver would have given it
        # (time zones, UUID representation, document class).
        self._codec_options: CodecOptions = (
            codec_options or bson.DEFAULT_CODEC_OPTIONS
        )
        self._codecs: collections.OrderedDict[str, CodecOptions] = (
            collections.OrderedDict()
        )
        # a bound scope was forgotten: results of a scope without options
        # would be decoded with the wrong ones, so they are not stored
        self._codecs_forgotten = False

    def bind_codec_options(self, scope: str, options: CodecOptions) -> None:
        self._codecs[scope] = options
        self._codecs.move_to_end(scope)
        while len(self._codecs) > self._MAX_SCOPES:
            forgotten, _ = self._codecs.popitem(last=False)
            self._codecs_forgotten = True
            for entry in [e for e in self.cache if e[0] == forgotten]:
                del self.cache[entry]

    def _version(self, scope: str) -> tuple[int, int]:
        return (self._epoch, self._versions.get(scope, 0))

    def _options(self, scope: str) -> CodecOptions:
        return self._codecs.get(scope, self._codec_options)

    def _freeze(self, scope: str, value: Any) -> Any:
        if isinstance(value, (dict, list)):
            try:
                return (
                    _BSON,
                    bson.encode(
                        {"v": value}, codec_options=self._options(scope)
                    ),
                )
            except (BSONError, OverflowError):
                # not encodable (a custom type): copy it instead
                pass
        return (_COPY, copy.deepcopy(value))

    def _thaw(self, scope: str, frozen: Any) -> Any:
        kind, payload = frozen
        if kind == _BSON:
            return bson.decode(payload, codec_options=self._options(scope))[
                "v"
            ]
        return copy.deepcopy(payload)

    async def get(self, scope: str, key: str) -> CacheRead:
        version = self._version(scope)
        try:
            item: CachedItem = self.cache.pop((scope, key))
        except KeyError:
            return CacheRead(None, version)
        if (
            item.version != version
            or datetime.datetime.now(tz=datetime.UTC) - item.timestamp
            > self.expiration_time
        ):
            return CacheRead(None, version)
        self.cache[scope, key] = item
        return CacheRead(self._thaw(scope, item.value), version)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        if version != self._version(scope):
            return
        if self._codecs_forgotten and scope not in self._codecs:
            return
        if self.capacity <= 0:
            # no room for any entry: nothing is cached
            return
        try:
            self.cache.pop((scope, key))
        except KeyError:
            if len(self.cache) >= self.capacity:
                self.cache.popitem(last=False)
        self.cache[scope, key] = CachedItem(
            value=self._freeze(scope, value), version=version
        )

    async def invalidate(self, scope: str) -> None:
        # One rule: the new version makes the old entries unreturnable and
        # nothing is scanned or deleted here. An entry of an older version is
        # dropped when it is read, or as the least recently used one when the
        # cache needs room.
        self._versions[scope] = self._versions.get(scope, 0) + 1
        self._versions.move_to_end(scope)
        if len(self._versions) > self._MAX_SCOPES:
            self._versions.popitem(last=False)
            # every version read or stored before is stale from now on
            self._epoch += 1

    @staticmethod
    def create_key(*args: Any) -> str:
        # Hashed so keys are fixed-length and free of whitespace/control
        # characters, which network backends (Memcached: 250 bytes) require.
        return hashlib.sha256(repr(args).encode()).hexdigest()


# Which cache backends hold results that depend on a collection, so a write
# to it can invalidate them. Keyed by collection name, then by the model class
# (so initialising a model again replaces its entry); the value is the backend
# and the collection name of the model. A view is listed under its own name
# and under the names of the collections it reads. The scope of a cache is the
# name of the database and of the collection, "shop.products", so the
# databases of one model do not share results.
_dependents: dict[str, dict[type, tuple[CacheBackend, str]]] = {}

# The classes that a cached model links to. A fetched link is
# part of the cached result, so a write to the collection of a linked class
# makes the result stale. The classes are kept, not their collection names: a
# linked class may be set up after the model that links to it, and its name is
# read when a write happens. Keyed by the model class, like `_dependents`.
_linked: dict[type, tuple[tuple[type, ...], CacheBackend, str]] = {}


# The cache backend of each class that has one (what `use_cache` sets up),
# kept here beside the registrations that invalidate it and not as an
# attribute written on the class of the user. A class that was not set up has
# no entry: it takes nothing from its parent.
_backends: ClassCache[CacheBackend] = ClassCache()


def clear_cache_registries() -> None:
    """Forget every cache backend and every dependent of a collection."""
    _backends.clear()
    _dependents.clear()
    _linked.clear()


for _name in ("_backends", "_dependents", "_linked"):
    process_state.register(
        f"beanie/_odm/cache.py:{_name}", clear_cache_registries
    )


def backend_of(model: Any) -> CacheBackend | None:
    """The cache backend of `model`, or None when it has none (or is not a
    class)."""
    return _backends.get(model)


def register_cache(
    model: type,
    backend: CacheBackend,
    collection: str,
    depends_on: Iterable[str],
    links_to: Iterable[type] = (),
) -> None:
    _backends.put(model, backend)
    for name in {collection, *depends_on}:
        _dependents.setdefault(name, {})[model] = (backend, collection)
    targets = tuple(dict.fromkeys(links_to))
    if targets:
        _linked[model] = (targets, backend, collection)


def forget_cache(model: type) -> None:
    """Take `model` out of the registrations that invalidate a cache, and
    drop its backend: the first step of setting up a class again."""
    _backends.forget(model)
    _linked.pop(model, None)
    for name in list(_dependents):
        _dependents[name].pop(model, None)
        if not _dependents[name]:
            del _dependents[name]


class CacheState(NamedTuple):
    """What a class had of the cache, to put it back."""

    backend: CacheBackend | None
    registrations: dict[str, tuple[CacheBackend, str]]
    linked: tuple[tuple[type, ...], CacheBackend, str] | None = None


def cache_state_of(model: type) -> CacheState:
    return CacheState(
        backend_of(model),
        {
            name: entries[model]
            for name, entries in _dependents.items()
            if model in entries
        },
        _linked.get(model),
    )


def restore_cache(model: type, state: CacheState) -> None:
    """Put the cache of `model` back as `cache_state_of` saw it (a setup that
    failed half way)."""
    forget_cache(model)
    if state.backend is not None:
        _backends.put(model, state.backend)
    for name, entry in state.registrations.items():
        _dependents.setdefault(name, {})[model] = entry
    if state.linked is not None:
        _linked[model] = state.linked


def _collection_of(target: Any) -> str | None:
    """The collection of a document class, or None while it is not set up."""
    try:
        return target.beanie_model.settings.name
    except (AttributeError, CollectionNotInitializedError):
        return None


def _links_of(target: Any) -> list[type]:
    """The classes that `target` links to (also the back links), none while
    the class is not set up."""
    try:
        fields = target.beanie_links.fields
    except (AttributeError, CollectionNotInitializedError):
        return []
    return [info.document_class for info in (fields or {}).values()]


def _models_linked_to(
    collection: str, database_name: str
) -> list[tuple[CacheBackend, str]]:
    """The cached models that work in the database `database_name` and read
    `collection` through a link, also through the links of the linked classes
    (a fetch goes as deep as the nesting)."""
    found: list[tuple[CacheBackend, str]] = []
    for model, (targets, backend, own) in list(_linked.items()):
        if not works_in_database(model, database_name):
            continue
        seen: set[type] = set()
        pending = list(targets)
        while pending:
            target = pending.pop()
            if target in seen:
                continue
            seen.add(target)
            if _collection_of(target) == collection:
                found.append((backend, own))
                break
            pending.extend(_links_of(target))
    return found


async def _invalidate_scope(
    backend: CacheBackend, scope: str
) -> CacheBackendError | None:
    """Make the results of one scope stale. A failure of the backend is
    returned as a `CacheBackendError` (the error of the backend is its cause);
    the caller decides what to do with it."""
    try:
        await backend.invalidate(scope)
    except CacheBackendError as error:
        return error
    except Exception as error:
        failure = CacheBackendError(
            f"The cache backend failed to invalidate '{scope}' "
            f"({type(error).__name__}: {error}).",
            hint=f"Cached results of '{scope}' may be stale until the "
            "backend works again: fix it, then call the clear_cache method "
            "of the model.",
        )
        failure.__cause__ = error
        return failure
    return None


async def invalidate_collection(
    collection: str,
    database_name: str,
    write_error: BaseException | None = None,
    *,
    strict: bool = False,
) -> None:
    """
    Make every cached result that depends on `collection` of the database
    `database_name` stale: only the models that work in that database, a
    class set up for another database keeps its cache. A view over a view
    follows: the view that was
    invalidated counts as written, too.

    A backend that fails does not stop the others: every scope is tried. After
    a write the failure is only logged as a warning (the write is done and
    stays; one rule for every backend), and noted on the error of the write when `write_error` is given (the write
    itself failed and its error is the one that must come out). With
    `strict` (the `clear_cache` call, which exists to fix a stale cache) the
    first failure is raised as a `CacheBackendError` after every scope was
    tried.
    """
    pending = [collection]
    seen: set[str] = set()
    done: set[tuple[int, str]] = set()
    first: CacheBackendError | None = None
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for backend, own in [
            *(
                entry
                for model, entry in _dependents.get(name, {}).items()
                if works_in_database(model, database_name)
            ),
            *_models_linked_to(name, database_name),
        ]:
            scope = f"{database_name}.{own}"
            if (id(backend), scope) in done:
                continue
            done.add((id(backend), scope))
            failure = await _invalidate_scope(backend, scope)
            if failure is not None:
                if strict:
                    first = first or failure
                else:
                    if write_error is None:
                        logger.warning(
                            "%s The write was applied and is not undone.",
                            failure,
                        )
                    else:
                        logger.warning("%s", failure)
                        write_error.add_note(str(failure))
            pending.append(own)
    if first is not None:
        raise first


@contextlib.asynccontextmanager
async def invalidates(*targets: tuple[str, str]) -> AsyncIterator[None]:
    """Around a write to the given (collection, database name) pairs: when
    the block ends, also when it raised (a bulk write can fail after some of
    it was applied), the cached results of those collections are made stale.
    A failing cache backend only warns; an error of the block stays the one
    that comes out, with a note about the cache."""
    try:
        yield
    except BaseException as error:
        for collection, database_name in targets:
            await invalidate_collection(collection, database_name, error)
        raise
    for collection, database_name in targets:
        await invalidate_collection(collection, database_name)


def scope_of(model: Any, backend: CacheBackend, database: Any = None) -> str:
    """
    The cache scope of a model: the name of the database it works in and of
    its collection. `database` is the one a query remembered, else the one of
    the active block, else the one the model was initialised with.
    """
    name = model.beanie_model.settings.name
    resolved = resolve_database(model, database)
    scope = f"{resolved.name}.{name}"
    # A backend that stores BSON must encode and decode a result with the
    # options of the client it came from (time zones, UUID representation),
    # or a hit differs from a miss. The options of a scope are told on every
    # use: the database of a scope can be another one with another client.
    backend.bind_codec_options(scope, resolved.codec_options)
    return scope


async def invalidating(
    model: Any,
    write: Awaitable[T],
    database: Any = None,
    document_id: Any = None,
) -> T:
    """
    Await a write to the collection of `model`, then invalidate the cached
    results of that collection, also when the write raised: a bulk write can
    fail after some of it was applied. A transaction is not special: the
    invalidation comes when the call returns, before the commit (see
    `Document.clear_cache`). The error of the write gets its place here, once:
    the database and the collection of `model`, and `document_id` when the
    write is the one of a single document.
    """
    async with invalidates(
        (
            model.beanie_model.settings.name,
            resolve_database(model, database).name,
        )
    ):
        try:
            return await write
        except DRIVER_CALL_ERRORS as error:
            reraise(
                with_place(
                    error,
                    model=model,
                    database=database,
                    document_id=document_id,
                )
            )

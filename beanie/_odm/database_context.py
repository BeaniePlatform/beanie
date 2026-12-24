"""
Which database a model reads and writes.

By default a model uses the database given to `init_beanie`. Inside
`async with db:` or `with db:` (where `db` is a `Database` handle) the same
models use `db` instead. The choice is kept in a context variable, so it
follows the code of the block, also into tasks started in it, and two tasks
at the same time do not mix their databases.

A query and a `BulkWriter` remember the database when they are created, a
document remembers the database it was loaded from or inserted into.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from functools import lru_cache
from types import MappingProxyType, TracebackType
from typing import (
    TYPE_CHECKING,
    Any,
    Protocol,
    Self,
    TypeVar,
    cast,
    runtime_checkable,
)
from weakref import WeakKeyDictionary

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie._odm import process_state
from beanie.exceptions import (
    CollectionNotInitializedError,
    DatabaseMismatchError,
    ExternalError,
    InitError,
    UsageError,
)

if TYPE_CHECKING:
    from beanie._odm.privileges import Privileges
    from beanie._odm.utils.init.server_info import ServerInfo

_current: ContextVar[AsyncDatabase | None] = ContextVar(
    "beanie_database", default=None
)
# True inside init_beanie, add_database and migrations: they work on a
# database that is not on the list of the class yet.
_setting_up: ContextVar[bool] = ContextVar("beanie_setting_up", default=False)

# The databases of each class: every one an init_beanie gave it (the last
# init sets the default database, while earlier databases stay known), the
# ones of `databases=` and `connection_strings=`, and those prepared with
# `add_database()`.
# A class has no fixed database; a block that names a database outside this
# list is refused. A class that is not in the map is not checked.
_known: "WeakKeyDictionary[type, set[AsyncDatabase]]" = WeakKeyDictionary()
# Named databases per class: alias -> AsyncDatabase (including the main
# database under its database name, plus every named entry from
# `init_beanie(databases=...)` and `add_database(..., name=...)`).
_named: "WeakKeyDictionary[type, dict[str, AsyncDatabase]]" = (
    WeakKeyDictionary()
)


def validate_database_name(name: object, *, where: str) -> str:
    """Ensure a database alias name is a non-empty, non-whitespace string."""
    if not isinstance(name, str) or not name.strip():
        raise InitError(
            f"{where}() database name must be a non-empty string, got {name!r}",
            hint="Pass a non-empty string name for the database.",
        )
    return name


def add_known_database(
    models: Iterable[type],
    database: AsyncDatabase,
    *,
    name: str | None = None,
) -> None:
    """add_database: `database` is ready for each of `models`."""
    alias = database.name if name is None else name
    for model in models:
        _known.setdefault(model, set()).add(database)
        _named.setdefault(model, {})[alias] = database


def known_databases_of(
    models: Iterable[type],
) -> dict[
    type,
    tuple[set[AsyncDatabase] | None, dict[str, AsyncDatabase] | None],
]:
    """The databases each of `models` is known to now (None: not in the map),
    to give back with `restore_known_databases`."""
    return {
        model: (
            None if (known := _known.get(model)) is None else set(known),
            None if (named := _named.get(model)) is None else dict(named),
        )
        for model in models
    }


def restore_known_databases(
    before: dict[
        type,
        tuple[set[AsyncDatabase] | None, dict[str, AsyncDatabase] | None],
    ],
) -> None:
    """Back to the databases `known_databases_of` returned."""
    for model, (known, named) in before.items():
        if known is None:
            _known.pop(model, None)
        else:
            _known[model] = known
        if named is None:
            _named.pop(model, None)
        else:
            _named[model] = named


def named_database_of(model: type, name: str) -> "Database":
    """Return the named `Database` handle registered for `model`."""
    named = _named.get(model)
    if named is not None and name in named:
        return Database(named[name])
    available = ", ".join(sorted(named)) if named else "none"
    raise DatabaseMismatchError(
        f"{model.__name__} has no database named {name!r} "
        f"(available: {available}).",
        hint="Register the database with add_database(db, name=..., "
        "document_models=[...]) or init_beanie(databases={...}).",
    )


def named_databases_of(model: type) -> "Mapping[str, Database]":
    """Read-only mapping of all named `Database` handles for `model`."""
    named = _named.get(model) or {}
    return MappingProxyType({key: Database(db) for key, db in named.items()})


def works_in_database(model: type, database_name: str) -> bool:
    """True when `model` is prepared for a database of this name. A class
    that is not in the map is not checked, so it counts as working in any."""
    known = _known.get(model)
    return known is None or any(db.name == database_name for db in known)


def check_known_database(model: Any, database: AsyncDatabase) -> None:
    """Refuse a database that the class was not prepared for."""
    if not isinstance(model, type):
        model = type(model)
    known = _known.get(model)
    if known is None or database in known or _setting_up.get():
        return
    raise DatabaseMismatchError(
        f"{model.__name__} is not prepared for database '{database.name}'. "
        "Call `await add_database(db, document_models=[...])` for it once "
        "(for example when a tenant is created), or pass the database to "
        "init_beanie(databases=[...]).",
        hint="Call add_database(db, document_models=[...]) for the model, or pass the database to init_beanie(databases=[...]).",
    )


def is_same_db(
    first: AsyncDatabase | None, second: AsyncDatabase | None
) -> bool:
    """The one way to ask whether two database objects are one database: the
    same object, or the same name on the same client (as the driver compares
    them). Two `client["shop"]` are two objects and one database."""
    if first is second:
        return True
    if first is None or second is None:
        return False
    return bool(first.name == second.name and first.client == second.client)


def _collection_in(database: AsyncDatabase, name: str) -> AsyncCollection:
    """A collection of another database than the one a model was initialised
    with. Cached per client object: databases of two clients to the same
    server compare equal, and the second must not get the collection of the
    first (it may be closed)."""
    return _collection_of_client(id(database.client), database, name)


@lru_cache(maxsize=1024)
def _collection_of_client(
    client_id: int, database: AsyncDatabase, name: str
) -> AsyncCollection:
    """The cache behind `_collection_in`. Bounded: a process with thousands of
    tenant databases must not keep all of them alive. The database is part of
    the key, so its client stays alive as long as the entry does and the
    `id` of the client cannot be reused for another one."""
    return database[name]


def clear_database_state() -> None:
    """Back to a single database process: no database list is kept, no block
    is active, and no collection of another database is cached."""
    _known.clear()
    _named.clear()
    _current.set(None)
    _collection_of_client.cache_clear()


def forget_known_databases(classes: set[type]) -> None:
    """The databases that the classes were used with are forgotten."""
    for model in classes:
        _known.pop(model, None)
        _named.pop(model, None)


process_state.register(
    "beanie/_odm/database_context.py:_known",
    clear_database_state,
    forget_known_databases,
)
process_state.register(
    "beanie/_odm/database_context.py:_named",
    clear_database_state,
    forget_known_databases,
)
process_state.register(
    "beanie/_odm/database_context.py:_current", clear_database_state
)


# the entries of the `Database` blocks that are open in this context
_entered: ContextVar[
    tuple[tuple["Database", Token[AsyncDatabase | None]], ...]
] = ContextVar("beanie_database_entries", default=())


class Database:
    """
    First-class Beanie handle for a MongoDB database.

    Wraps a PyMongo `AsyncDatabase`, acts as a sync/async context manager
    activating that database for all Document operations inside the block,
    and provides common async database commands (`ping`, `server_info`,
    `collections`, `privileges`):

    ```python
    eu = Order.beanie_model.database("eu")
    async with eu:
        await Order.find(Order.total > 10).to_list()
    ```

    Blocks nest, and the outer database comes back at the end of the inner
    block. Entering a block does no I/O.
    """

    __slots__ = ("_database",)

    def __init__(self, database: AsyncDatabase[Any]) -> None:
        if not isinstance(database, AsyncDatabase):
            raise InitError(
                "Database() needs a pymongo AsyncDatabase, got "
                f"{type(database).__name__}",
                hint="Pass a pymongo AsyncDatabase, for example client['shop'].",
            )
        self._database = database

    @property
    def name(self) -> str:
        """The MongoDB database name."""
        return self._database.name

    @property
    def raw(self) -> AsyncDatabase[Any]:
        """The underlying PyMongo `AsyncDatabase`."""
        return self._database

    def __repr__(self) -> str:
        return f"Database({self._database.name!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Database):
            return NotImplemented
        return is_same_db(self._database, other._database)

    def __hash__(self) -> int:
        return hash((self._database.client, self._database.name))

    def __enter__(self) -> Self:
        # the token of this entry is kept in the CONTEXT of the code that
        # entered, not on this object: one object used by two tasks at once
        # has one token per task
        token = _current.set(self._database)
        _entered.set((*_entered.get(), (self, token)))
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        entries = _entered.get()
        place = next(
            (
                index
                for index in range(len(entries) - 1, -1, -1)
                if entries[index][0] is self
            ),
            None,
        )
        if place is None:
            raise UsageError(
                "Database context block is left in another context than the "
                "one that entered it, or was not entered",
                hint="Enter and leave the block in the same task: wrap the "
                "test body in `async with db:`, do not enter it before a "
                "`yield` of an async fixture.",
            )
        token = entries[place][1]
        try:
            _current.reset(token)
        except ValueError as error:
            raise UsageError(
                "Database context block is left in another context than the "
                "one that entered it",
                hint="Enter and leave the block in the same task: wrap the "
                "test body in `async with db:`, do not enter it before a "
                "`yield` of an async fixture.",
            ) from error
        _entered.set(entries[:place] + entries[place + 1 :])

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, traceback)

    async def ping(self) -> bool:
        """Send a `ping` command to the database and return True on success."""
        try:
            reply = await self._database.command("ping")
        except PyMongoError as error:
            raise ExternalError(
                f"ping failed for database '{self._database.name}': {error}",
                hint="Check the MongoDB connection and that the server is reachable.",
            ) from error
        return bool(reply.get("ok"))

    async def server_info(self) -> "ServerInfo":
        """Read server version and collection metadata for this database."""
        from beanie._odm.utils.init.server_info import ServerInfo

        info = ServerInfo()
        try:
            await info.load(self._database)
        except PyMongoError as error:
            raise ExternalError(
                f"could not read server info for database "
                f"'{self._database.name}': {error}",
                hint="Check the MongoDB connection and that the user may run "
                "buildInfo and listCollections.",
            ) from error
        return info

    async def collections(self, *, include_system: bool = False) -> list[str]:
        """List collection names in this database."""
        try:
            names = await self._database.list_collection_names(
                authorizedCollections=True, nameOnly=True
            )
        except PyMongoError as error:
            raise ExternalError(
                f"could not list collections in database "
                f"'{self._database.name}': {error}",
                hint="Check the MongoDB connection and that the user may run "
                "listCollections.",
            ) from error
        if include_system:
            return list(names)
        return [name for name in names if not name.startswith("system.")]

    async def privileges(self) -> "Privileges":
        """Read the connected user's MongoDB privileges via `connectionStatus`."""
        from beanie._odm.privileges import probe

        return await probe(self._database, strict=True)


@contextmanager
def bound_database(database: AsyncDatabase) -> Iterator[None]:
    """Database activation as a plain function of the block: for init_beanie,
    which works on the database it was given."""
    token = _current.set(database)
    setting_up = _setting_up.set(True)
    try:
        yield
    finally:
        _setting_up.reset(setting_up)
        _current.reset(token)


def current_database() -> AsyncDatabase | None:
    """The database of the active block, or None outside any block."""
    return _current.get()


def resolve_database(
    model: Any, database: AsyncDatabase | None = None
) -> AsyncDatabase:
    """
    The database a call on `model` goes to: the given one, else the one of the
    active block, else the one the model was initialised with.
    """
    if database is not None:
        return database
    current = _current.get()
    if current is not None:
        check_known_database(model, current)
        return current
    default = model.beanie_model.settings.attached_database
    if default is None:
        raise not_initialized(model)
    return default


def database_to_remember(model: Any) -> AsyncDatabase | None:
    """
    What a query or a document remembers when it is made: the database of the
    active block, else the default database of the model. It never depends on
    whether a block was used before.
    """
    current = _current.get()
    if current is not None:
        check_known_database(model, current)
        return current
    return model.beanie_model.settings.attached_database


def not_initialized(model: Any) -> CollectionNotInitializedError:
    """The error of a class that `init_beanie` has not set up: it names the
    class and the call that fixes it."""
    name = getattr(model, "__name__", "this class")
    return CollectionNotInitializedError(
        f"{name} is not set up: it has no collection yet.",
        hint="Call `await init_beanie(database=..., document_models=[...])` "
        f"with {name} in the list before you use it.",
    )


def default_database(model: Any) -> AsyncDatabase | None:
    """The default database of `model` (the one of the last `init_beanie`),
    whatever block is active."""
    return model.beanie_model.settings.attached_database


def collection_of(
    model: Any, database: AsyncDatabase | None = None
) -> AsyncCollection:
    """The collection of `model` in `database` (see `resolve_database`)."""
    settings = model.beanie_model.settings
    if database is None:
        database = _current.get()
        if database is None:
            collection = settings.attached_collection
            if collection is None:
                raise not_initialized(model)
            return collection
    attached_database = settings.attached_database
    if (
        attached_database is not None
        and database.client is attached_database.client
        and is_same_db(database, attached_database)
    ):
        if settings.attached_collection is None:
            raise not_initialized(model)
        return settings.attached_collection
    name = settings.name
    if name is None:
        raise not_initialized(model)
    return _collection_in(database, name)


def collection_name_of(model: Any) -> str:
    """The name of the collection of `model`. It is the same in every database,
    so no database is needed to know it."""
    name = model.beanie_model.settings.name
    if name is None:
        raise not_initialized(model)
    return cast(str, name)


def check_same_database(
    document: Any, remembered: AsyncDatabase | None, current: AsyncDatabase
) -> None:
    """A document is saved only into the database it belongs to."""
    if remembered is not None and not is_same_db(remembered, current):
        raise DatabaseMismatchError(
            f"this {type(document).__name__} was loaded from database "
            f"'{remembered.name}', but the current database is "
            f"'{current.name}'. To copy it, build a new document in this "
            "block: Model(**doc.model_dump(exclude={'id'})).insert(). To "
            f"write it back, leave this block or enter "
            f"Database(<the database '{remembered.name}'>).",
            hint="Build a new document in this block, or leave the block before you write it back.",
        )


@runtime_checkable
class DatabaseOwner(Protocol):
    """
    What a document and a query have in common: they belong to a database.
    `is_same_database` and `same_database` ask this contract instead of
    looking for attribute names on an unknown object.
    """

    def remembered_database(self) -> AsyncDatabase | None:
        """The database the object remembers, or None (a new one)."""
        ...

    def database_model(self) -> Any:
        """The model class whose default database is the fallback."""
        ...


@runtime_checkable
class DatabaseAdopter(Protocol):
    """A document that is marked as loaded from a database."""

    def remember_loaded_from(self, ref: "DatabaseRef") -> None: ...


def _database_of(item: Any) -> AsyncDatabase:
    """The database a document or a query belongs to: the one it remembers,
    else the default database of its class."""
    if not (
        callable(getattr(type(item), "remembered_database", None))
        and callable(getattr(type(item), "database_model", None))
        and isinstance(item, DatabaseOwner)
    ):
        raise UsageError(
            "is_same_database() compares a document or a query with another "
            f"document or query, got {type(item).__name__}",
            hint="Pass a document or a query.",
        )
    remembered = item.remembered_database()
    if remembered is None:
        remembered = (
            item.database_model().beanie_model.settings.attached_database
        )
    if remembered is None:
        raise not_initialized(item.database_model())
    return remembered


def same_database(one: Any, other: Any) -> bool:
    """Whether two documents or queries use the same database: the same
    client (as the driver compares them) and the same name."""
    return is_same_db(_database_of(one), _database_of(other))


F = TypeVar("F", bound=Callable[..., Any])


class DatabaseRef:
    """
    What a document keeps of its database. A copy of a document (`deepcopy`,
    `model_copy(deep=True)`) shares it: a database cannot be copied.
    """

    __slots__ = ("database",)

    def __init__(self, database: AsyncDatabase) -> None:
        self.database = database

    def __deepcopy__(self, memo: dict[int, Any]) -> "DatabaseRef":
        return self

    def __copy__(self) -> "DatabaseRef":
        return self

    # The database is not data of a document: `==` compares fields and id
    # only, so a reference equals any other one and an empty one (None).
    def __eq__(self, other: object) -> bool:
        return other is None or isinstance(other, DatabaseRef)

    def __hash__(self) -> int:
        return hash(None)

    # A database cannot be pickled: after unpickling nothing is remembered.
    def __reduce__(self) -> tuple[Any, ...]:
        return (type(None), ())


def adopt(results: Any, database: AsyncDatabase | None) -> None:
    """Mark the documents among `results` (one, or a list) as loaded from
    `database`. Does nothing without a remembered database."""
    if database is None:
        return
    items: Iterable[Any] = results if isinstance(results, list) else (results,)
    ref = DatabaseRef(database)
    for item in items:
        if isinstance(item, DatabaseAdopter):
            item.remember_loaded_from(ref)


def database_for(document: Any) -> AsyncDatabase | None:
    """
    The database a method of `document` works in: the one the document was
    loaded from (or inserted into), wherever the method is called. None for a
    document that is bound to nothing yet. In a block of another database it
    is refused.
    """
    ref = document._loaded_from
    if ref is None:
        return None
    remembered = ref.database
    block = _current.get()
    if block is not None and not is_same_db(block, remembered):
        check_same_database(document, remembered, block)
    return remembered


@contextmanager
def bound_to(
    document: Any,
    default: AsyncDatabase | None = None,
    adopt_new: bool = True,
) -> Iterator[AsyncDatabase | None]:
    """
    Around a write of `document`: gives the database it is bound to (see
    `database_for`). A document that is bound to nothing takes the database
    of the block (or the default database of its class) when the write has
    gone through, or may have: a failed later step (a hook) leaves it stored
    there. A write that the database itself refused binds nothing.

    `default` is the database of the owner when the write is a step of a
    cascade: a linked document that is bound to nothing takes it, not the
    database of the block, and a bound one is judged against it. The ambient
    database is not touched: the code that the write runs gets its database as
    an argument, and a hook of the user runs where the caller is.

    A write that queues on a BulkWriter does not adopt (`adopt_new=False`):
    the writer gives a new document its database.
    """
    if default is not None:
        # a step of a cascade is judged against the database of its owner
        ref = document._loaded_from
        database = None if ref is None else ref.database
        if database is not None:
            check_same_database(document, database, default)
            yield database
            return
        check_known_database(type(document), default)
        if not adopt_new:
            yield default
            return
        with _binding_after(document, default):
            yield default
        return
    database = database_for(document)
    if database is not None:
        yield database
        return
    if not adopt_new:
        yield None
        return
    new = database_to_remember(type(document))
    with _binding_after(document, new):
        yield None


@contextmanager
def _binding_after(document: Any, new: AsyncDatabase | None) -> Iterator[None]:
    try:
        yield
    except PyMongoError:
        raise
    except BaseException:
        if new is not None:
            document.remember_loaded_from(DatabaseRef(new))
        raise
    if new is not None:
        document.remember_loaded_from(DatabaseRef(new))

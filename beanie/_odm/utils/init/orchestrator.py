import inspect
import logging
from collections.abc import Mapping, Sequence
from contextlib import suppress
from types import EllipsisType
from typing import Any, TypeAlias, cast

from pydantic import BaseModel
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.driver_info import DriverInfo
from pymongo.errors import PyMongoError
from pymongo.uri_parser import parse_uri

from beanie._encryption._prepare import client_options
from beanie._encryption._prepare import prepare as prepare_encryption
from beanie._odm import binding, process_state
from beanie._odm.database_context import (
    add_known_database,
    bound_database,
    is_same_db,
    known_databases_of,
    restore_known_databases,
    validate_database_name,
)
from beanie._odm.enums import ViewChange
from beanie._odm.fields import FieldHandle, Keys
from beanie._odm.registry import DocsRegistry
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.error_context import in_database, with_place
from beanie._odm.utils.init.document import DocumentInitializer
from beanie._odm.utils.init.link_targets import check_link_targets
from beanie._odm.utils.init.model_checks import check_class_names
from beanie._odm.utils.init.options import InitOptions
from beanie._odm.utils.init.prepare import (
    add_database,
)
from beanie._odm.utils.init.result import InitResult
from beanie._odm.utils.init.server_info import ServerInfo
from beanie._odm.utils.init.shared import (
    PutBack,
    check_models_given,
    check_removed_collection_class,
    get_model,
)
from beanie._odm.utils.init.view import (
    ViewInitializer,
    check_view_names,
    resolve_view_change,
)
from beanie._odm.utils.query_checks import require_bool
from beanie._odm.views import View
from beanie.documents import Document
from beanie.exceptions import BeanieError, InitError, ModelError


def _driver_metadata() -> DriverInfo:
    """What the driver tells the server about the library. Read at the call:
    `beanie` is not finished importing when this module is."""
    from beanie import __version__

    return DriverInfo(name="beanie", version=__version__)


# A model given to init_beanie: the class, or the dotted path to it.
ModelRef: TypeAlias = type[Document] | type[View] | str


def _name_in(connection_string: str) -> str | None:
    """The database name of a connection string, None when it has none; a
    string that cannot be parsed raises the error of pymongo."""
    name = parse_uri(connection_string, warn=False).get("database")
    return str(name) if name else None


def _database_name(
    database: AsyncDatabase | None, connection_string: str | None
) -> str | None:
    """The name of the database of the call, when it is known without
    talking to the server: the given database, or the one in the string."""
    if database is not None:
        return str(database.name)
    if connection_string is None:
        return None
    # a string that cannot be parsed has no name; the check of the arguments
    # reports it where it always did
    with suppress(PyMongoError, ValueError):
        return _name_in(connection_string)
    return None


def _resolve_model(
    item: object,
) -> type[Document] | type[View]:
    """The class for one item of `document_models`: a Document or View class,
    or a dotted path that leads to one."""
    model = get_model(item) if isinstance(item, str) else item
    if isinstance(model, type) and issubclass(model, (Document, View)):
        return model
    raise InitError(
        f"{item!r} is not a Document or View class or a dotted path to one",
        hint="Pass the class itself, or its dotted path as text, for example 'myapp.models.User'.",
    )


def _sorted_by_kind(
    models: list[type[Document] | type[View]],
) -> list[type[Document] | type[View]]:
    """Documents first, then Views; the order inside a kind is kept."""

    def rank(model: type) -> int:
        return 1 if issubclass(model, View) else 0

    return sorted(models, key=rank)


log = logging.getLogger("beanie.init")

# The classes of a closed result that a later init took over: the settings the
# closed result made (by id, kept alive here) and how to put it back, done when
# the later init is released.
_LATER_RELEASE: dict[int, tuple[Any, PutBack]] = {}
process_state.register(
    "beanie/_odm/utils/init/orchestrator.py:_LATER_RELEASE",
    _LATER_RELEASE.clear,
)


def _put_back_quietly(put_back: PutBack) -> None:
    """Put a class back; a class that cannot be put back must not hide the
    error that made the call fail and must not stop the others, so the error
    type is logged and the next class is put back."""
    try:
        put_back()
    except Exception as error:
        log.warning("a class was not put back: %s", type(error).__name__)


class Initializer:
    database: AsyncDatabase
    document_models: list[type[Document] | type[View]]
    # the classes set up by this init (filled when it ends), parents first
    initialised: list[type]
    server_info: ServerInfo
    _owned_client: AsyncMongoClient | None
    _document_initializer: DocumentInitializer
    _view_initializer: ViewInitializer

    def __init__(
        self,
        database: AsyncDatabase | None = None,
        connection_string: str | None = None,
        document_models: Sequence[ModelRef] | None = None,
        allow_index_dropping: bool = False,
        recreate_views: bool = False,
        skip_indexes: bool = False,
        skip_search_indexes: bool = False,
        fast_start: bool = False,
        wait_for_search_indexes: bool = False,
        search_index_poll_interval: float = 2.0,
        search_index_timeout: float = 300.0,
        strict_settings: bool = True,
        on_view_change: ViewChange | str | EllipsisType = ...,
        v2_compatibility: bool = False,
        ignore_hidden_marker: bool = False,
        shared_collections: bool = False,
        manage_schema: bool = False,
        keys: Keys | None = None,
    ):
        """
        Check the arguments, resolve the models, make the client when a
        connection string is given and prepare everything that awaiting the
        initializer needs. It never talks to the server.

        :param database: a pymongo database made by the caller. Give this or
            `connection_string`.
        :param connection_string: a MongoDB connection string with the
            database name, for a client that Beanie makes (and closes if the
            init fails).
        :param document_models: classes or dotted paths ("module.Class") of
            Documents and Views. Must be given and name at least one class.
        :raises InitError: for a missing or doubled database argument,
            missing or empty models, an item that is no model, or an unknown
            `on_view_change`.
        """
        require_bool("allow_index_dropping", allow_index_dropping)
        require_bool("skip_indexes", skip_indexes)
        if isinstance(document_models, str):
            raise InitError(
                "document_models is a text, not a list of models",
                hint="Pass `connection_string=` by name only (the second "
                "position is document_models): "
                "init_beanie(connection_string=..., document_models=[...]) "
                "or init_beanie(database, [Model]).",
            )
        with in_database(_database_name(database, connection_string)):
            if (database is None) == (connection_string is None):
                raise InitError(
                    "give either database or connection_string to init_beanie, "
                    "not none and not both",
                    hint="Pass database=... or connection_string=..., one of them.",
                )
            if document_models is None:
                raise InitError(
                    "document_models must be given to init_beanie",
                    hint="Pass document_models=[User, Order] to init_beanie.",
                )
            check_models_given(
                document_models,
                "document_models must name at least one class",
                "init_beanie",
            )
            view_change = resolve_view_change(on_view_change, recreate_views)
            models = _sorted_by_kind(
                [_resolve_model(item) for item in document_models]
            )
            check_class_names(models)
            check_view_names(models)
            if connection_string is not None and not _name_in(
                connection_string
            ):
                raise InitError(
                    "the connection string needs a database name, for example "
                    "mongodb://localhost:27017/shop",
                    hint="Put the database name after the host: "
                    "mongodb://localhost:27017/shop, or pass database=... "
                    "instead of connection_string.",
                )

        for model in models:
            DocsRegistry.register(
                model.__name__, cast("type[BaseModel]", model)
            )

        for model in models:
            if not getattr(model, "__pydantic_complete__", True):
                DocsRegistry.rebuild_model(cast("type[BaseModel]", model))

        check_link_targets(models)
        self.initialised = []
        self._hooked: set[type] = set()
        self.document_models = models
        self.fast_start = fast_start
        self.server_info = ServerInfo()
        self._owned_client = None
        client: AsyncMongoClient
        if database is not None:
            # one of the two is given, checked at the top of the call
            client = database.client
            client.append_metadata(_driver_metadata())
        else:
            client = AsyncMongoClient(
                connection_string,
                driver=_driver_metadata(),
                auto_encryption_opts=client_options(
                    models,
                    keys,
                    _database_name(None, connection_string),
                ),
            )
            self._owned_client = client
        self.database = (
            database if database is not None else client.get_default_database()
        )
        fields = FieldHandle()
        self._undo: list[PutBack] = []
        self._made: dict[type, Any] = {}
        self._document_initializer = DocumentInitializer(
            database=self.database,
            options=InitOptions(
                allow_index_dropping=allow_index_dropping,
                skip_indexes=skip_indexes,
                skip_search_indexes=skip_search_indexes,
                fast_start=fast_start,
                wait_for_search_indexes=wait_for_search_indexes,
                search_index_poll_interval=search_index_poll_interval,
                search_index_timeout=search_index_timeout,
                strict_settings=strict_settings,
                v2_compatibility=v2_compatibility,
                ignore_hidden_marker=ignore_hidden_marker,
                shared_collections=shared_collections,
                manage_schema=manage_schema,
            ),
            server_info=self.server_info,
            fields=fields,
            undo=self._undo,
        )
        self._view_initializer = ViewInitializer(
            database=self.database,
            fast_start=fast_start,
            server_info=self.server_info,
            strict_settings=strict_settings,
            on_view_change=view_change,
            fields=fields,
            undo=self._undo,
        )

    @property
    def owned_client(self) -> AsyncMongoClient | None:
        """The client made for `connection_string=`, None for a given
        database."""
        return self._owned_client

    def put_back_classes(self) -> None:
        """Put every class this call set up back as it was before the call,
        the last class first. A class that cannot be put back does not hide
        the error that made the call fail, and the others are still put
        back. What the process kept for them goes too."""
        for put_back in reversed(self._undo):
            _put_back_quietly(put_back)
        self._forget_put_back()
        self._undo.clear()

    def release_classes(self) -> None:
        """Put back the classes of this init that it still owns (used when
        `InitResult.close()` releases the classes of its result). A class that
        a later init set up again carries other settings: it belongs to that
        init and is left alone, and when that init is released later, this init
        is put back after it, so a class does not stay set up for a result that
        is closed."""
        for put_back in reversed(self._undo):
            cls = put_back.cls
            made = self._made.get(cls)
            current = binding.settings_of(cls)
            if current is None:
                continue
            if current is not made:
                _LATER_RELEASE[id(made)] = (made, put_back)
                continue
            _put_back_quietly(put_back)
            # the class is back as an earlier init left it: put that init
            # back too, if it was closed meanwhile
            while (
                entry := _LATER_RELEASE.pop(id(binding.settings_of(cls)), None)
            ) is not None:
                _put_back_quietly(entry[1])
        self._forget_put_back()
        self._undo.clear()

    def _forget_put_back(self) -> None:
        """What the process kept for a class that is not set up any more
        goes too; a class that is still set up for an earlier init keeps it."""
        process_state.forget(
            {
                put_back.cls
                for put_back in self._undo
                if binding.settings_of(put_back.cls) is None
            }
        )

    def __await__(self):
        try:
            if not self.fast_start:
                with in_database(self.database.name):
                    yield from self.server_info.load(self.database).__await__()
            # The whole family of a collection is known before any class of
            # it is set up (what is dropped or created depends on it).
            self._document_initializer.announce(
                [m for m in self.document_models if issubclass(m, Document)]
            )
            for model in self.document_models:
                yield from self.init_class(model).__await__()
            yield from self._document_initializer.apply_schemas().__await__()
            self.initialised = list(
                dict.fromkeys(
                    [
                        *self._document_initializer.inited_classes,
                        *(
                            m
                            for m in self.document_models
                            if issubclass(m, View)
                        ),
                    ]
                )
            )
            # what this init made of each class, to tell later whether the
            # class is still the one of this init
            self._made = {
                put_back.cls: binding.settings_of(put_back.cls)
                for put_back in self._undo
            }
        except BaseException:
            # A failed call leaves no half-configured class: what the call
            # set up is put back, the last class first, before the client
            # is released.
            self.put_back_classes()
            # A failed init hands the caller no way to reach the client it
            # built from connection_string=, so release it here.
            if self._owned_client is not None:
                yield from self._owned_client.close().__await__()
            raise

    async def init_class(self, cls: type[Document] | type[View]):
        """
        Init Document or View based class.

        :param cls:
        :return:
        """
        try:
            before = len(self._document_initializer.inited_classes)
            if issubclass(cls, Document):
                await self._document_initializer.init_document(cls)

            if issubclass(cls, View):
                check_removed_collection_class(cls)
                await self._view_initializer.init_view(cls)

            # A parent that is not in the list counts as listed (decision
            # 924 A of Roman): it was set up on the way, so its hook runs
            # too, parents first, once per class.
            newly = self._document_initializer.inited_classes[before:]
            for model in (*newly, cls):
                await self._run_custom_init(model)
        except BeanieError as error:
            # an error of init has the database it runs against, and the
            # collection once the class is bound
            raise with_place(
                error, model=cls, database_name=self.database.name
            )

    async def _run_custom_init(self, cls: type[Document] | type[View]):
        """The init hook of the class: an async classmethod, awaited once per
        class in one init."""
        if cls in self._hooked:
            return
        self._hooked.add(cls)
        hook = cls.custom_init
        if not (inspect.ismethod(hook) and inspect.iscoroutinefunction(hook)):
            raise ModelError(
                f"{cls.__name__}: custom_init must be an async "
                "classmethod: async def custom_init(cls)",
                hint="Write it as @classmethod followed by async def "
                "custom_init(cls): ..., or remove the name.",
            )
        await hook()


@wrap_driver_errors
async def init_beanie(
    database: AsyncDatabase | None = None,
    document_models: Sequence[ModelRef] | None = None,
    *,
    connection_string: str | None = None,
    allow_index_dropping: bool = False,
    recreate_views: bool = False,
    skip_indexes: bool = False,
    skip_search_indexes: bool = False,
    fast_start: bool = False,
    wait_for_search_indexes: bool = False,
    search_index_poll_interval: float = 2.0,
    search_index_timeout: float = 300.0,
    databases: Mapping[str, AsyncDatabase]
    | Sequence[AsyncDatabase]
    | None = None,
    strict_settings: bool = True,
    on_view_change: ViewChange | str | EllipsisType = ...,
    v2_compatibility: bool = False,
    connection_strings: Sequence[str] | None = None,
    ignore_hidden_marker: bool = False,
    manage_schema: bool = False,
    keys: Keys | None = None,
) -> InitResult:
    """
    Beanie initialization

    :param database: the pymongo database to use, if you made one.
    :param document_models: the models to set up, as classes or as dotted
        import paths in strings. Must be given.
    :param connection_string: by name only. A MongoDB connection string, to
        let Beanie make the client itself. Give this or `database`, not both.
    :param allow_index_dropping: bool - if index dropping is allowed.
        Defaults to False.
    :param recreate_views: bool - the old name of
        `on_view_change=ViewChange.RECREATE`. It works and warns.
    :param skip_indexes: bool - when True, regular index creation/dropping
        is skipped entirely for the given models, leaving index management
        to the caller. Defaults to False.
    :param skip_search_indexes: bool - the same for Atlas Search indexes
        (`Settings.search_indexes`), including the wait. Defaults to False.
    :param fast_start: bool - register document classes in-process only,
        with no network round-trip at all (implies skip_indexes and skip_search_indexes) - for a
        serverless cold start that needs models usable immediately and
        manages indexes/collections separately. Raises `NotSupportedError`
        for `View` classes or `Document` classes with a `timeseries`
        setting, rather than silently doing network work for them
        anyway. Defaults to False.
    :param wait_for_search_indexes: bool - if set, block until every declared
        search index reports queryable: true before returning. Defaults to
        False.
    :param search_index_poll_interval: float - seconds between
        list_search_indexes() polls when wait_for_search_indexes is set.
        Defaults to 2.0.
    :param search_index_timeout: float - seconds to wait for search indexes
        to become queryable before raising SearchIndexTimeoutError. Defaults
        to 300.0.
    :param databases: Optional[Mapping[str, AsyncDatabase] | Sequence[AsyncDatabase]] -
        more databases to prepare for the models (see `add_database`), either
        as a mapping of alias name to `AsyncDatabase` or as a sequence keyed
        by `db.name`. Defaults to None.
    :param strict_settings: bool - when True, an attribute in a model's
        `Settings` class that Beanie has no setting for (a typo such as
        `use_state_managment`) raises `ModelError`. Set it to False to
        keep attributes of your own in `Settings`. Defaults to True.
    :param v2_compatibility: bool - when True, the keys Beanie stores next
        to the fields (`revision_id`, `deleted_at` in the row) keep their
        2.x names. It changes only these stored names, nothing else of 3.0.
        A key name set in a class `Settings` beats the flag. Defaults to False.
    :param on_view_change: ViewChange - what to do when a view in the
        database is not the one the class declares: `ViewChange.RAISE`
        (default) raises `ViewChangedError`, `ViewChange.RECREATE` drops and
        creates it again, `ViewChange.WARN` logs a warning and keeps the old
        one. The text spellings "raise", "recreate" and "warn" work too.
    :param ignore_hidden_marker: bool - a field with
        `json_schema_extra={"hidden": True}` is refused with `ModelError`
        (Beanie hides nothing with this marker, use `Field(exclude=True)`).
        When True the key is left as a plain schema extra and the field stays
        visible. Defaults to False.
    :param manage_schema: bool - when True, create or update the
        `$jsonSchema` validator of the collection of each model (level
        moderate, action error), which needs the `collMod` right. A
        `Settings.manage_schema` of a class beats this argument. Views, time
        series collections and models with a type that does not translate to
        a schema are skipped without an error. The databases of `databases`
        and `connection_strings` get the schema too. Defaults to False.
    :param connection_strings: Optional[Sequence[str]] - connection strings
        of more databases to prepare, like `databases`, but Beanie makes the
        clients (each string must contain the database name) and closes
        them in `InitResult.close()`. Defaults to None.
    :param keys: Keys - the root the keys of the encrypted fields
        (`Annotated[str, Encrypted(...)]`) are made from:
        `Keys(root=secret_bytes)`. Needed when a model has an encrypted
        field. The call proves that the fields really are encrypted and
        that a stored value can be read with these keys. Defaults to None.
    :return: InitResult - the main database and client, every prepared
        database, the models, and `close()` for the clients Beanie made.
    """

    with in_database(_database_name(database, connection_string)):
        if fast_start and (databases or connection_strings):
            given = "databases" if databases else "connection_strings"
            raise InitError(
                f"fast_start=True makes no call to the server, and the extra "
                f"databases of {given}= would be read and get their indexes. "
                f"The two cannot be given together.",
                hint="Prepare the extra databases in another step with "
                "add_database() (it talks to the server), or leave fast_start "
                "off.",
            )

        extra_strings = list(connection_strings or ())
        for string in extra_strings:
            if not _name_in(string):
                raise InitError(
                    "every connection string in connection_strings must "
                    "contain the database name, for example "
                    "mongodb://localhost:27017/shop",
                    hint="Add the database name to the string, for example `mongodb://localhost:27017/shop`.",
                )

        named_extras: list[tuple[str, AsyncDatabase]] = []
        if isinstance(databases, Mapping):
            for alias, extra_db in databases.items():
                valid_alias = validate_database_name(
                    alias, where="init_beanie"
                )
                if not isinstance(extra_db, AsyncDatabase):
                    raise InitError(
                        f"init_beanie(databases=...) needs pymongo "
                        f"AsyncDatabase values, got {type(extra_db).__name__} "
                        f"for {valid_alias!r}",
                        hint="Pass a pymongo AsyncDatabase for every entry in databases=.",
                    )
                named_extras.append((valid_alias, extra_db))
        elif databases is not None:
            for extra_db in databases:
                if not isinstance(extra_db, AsyncDatabase):
                    raise InitError(
                        f"init_beanie(databases=...) needs pymongo "
                        f"AsyncDatabase values, got {type(extra_db).__name__}",
                        hint="Pass pymongo AsyncDatabase objects in databases=.",
                    )
                named_extras.append((extra_db.name, extra_db))

        view_change = resolve_view_change(on_view_change, recreate_views)

    initializer = Initializer(
        database=database,
        connection_string=connection_string,
        document_models=document_models,
        allow_index_dropping=allow_index_dropping,
        recreate_views=False,
        skip_indexes=skip_indexes,
        skip_search_indexes=skip_search_indexes,
        fast_start=fast_start,
        wait_for_search_indexes=wait_for_search_indexes,
        search_index_poll_interval=search_index_poll_interval,
        search_index_timeout=search_index_timeout,
        strict_settings=strict_settings,
        on_view_change=view_change,
        v2_compatibility=v2_compatibility,
        ignore_hidden_marker=ignore_hidden_marker,
        manage_schema=manage_schema,
        keys=keys,
    )
    with bound_database(initializer.database):
        await initializer
    try:
        await prepare_encryption(
            [m for m in initializer.initialised if issubclass(m, Document)],
            keys,
        )
    except BaseException:
        initializer.put_back_classes()
        if initializer.owned_client is not None:
            await initializer.owned_client.close()
        raise
    # The database of this init joins the list of each class of it; the
    # earlier ones stay. The extra ones are added by add_database below. A
    # call that fails from here on gives the lists back.
    known_before = known_databases_of(initializer.initialised)
    add_known_database(initializer.initialised, initializer.database)

    owned: list[AsyncMongoClient] = []
    if initializer.owned_client is not None:
        owned.append(initializer.owned_client)
    prepared: list[AsyncDatabase] = [initializer.database]
    try:
        for alias, extra in named_extras:
            if alias == initializer.database.name and not is_same_db(
                extra, initializer.database
            ):
                raise InitError(
                    f"database alias {alias!r} collides with the main "
                    f"database '{initializer.database.name}'",
                    hint="Choose a different alias name in databases={...} "
                    "for a different database.",
                )
        for string in extra_strings:
            client: AsyncMongoClient = AsyncMongoClient(
                string, driver=_driver_metadata()
            )
            owned.append(client)
            extra_from_uri = client.get_default_database()
            named_extras.append((extra_from_uri.name, extra_from_uri))
        for alias, extra in named_extras:
            if any(is_same_db(extra, done) for done in prepared):
                add_known_database(initializer.initialised, extra, name=alias)
                continue
            await add_database(
                extra,
                name=alias,
                document_models=initializer.initialised,
                allow_index_dropping=allow_index_dropping,
                skip_indexes=skip_indexes,
                skip_search_indexes=skip_search_indexes,
                wait_for_search_indexes=wait_for_search_indexes,
                search_index_poll_interval=search_index_poll_interval,
                search_index_timeout=search_index_timeout,
                on_view_change=view_change,
                manage_schema=manage_schema,
            )
            prepared.append(extra)
    except BaseException:
        # the classes of the call are put back before any client is closed
        initializer.put_back_classes()
        restore_known_databases(known_before)
        for client in owned:
            await client.close()
        raise
    result = InitResult(
        database=initializer.database,
        databases=prepared,
        document_models=initializer.document_models,
        server_info=initializer.server_info,
        owned_clients=owned,
    )
    result._release_classes = initializer.release_classes
    return result

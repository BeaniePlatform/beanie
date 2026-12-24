"""
The admin panel as an ASGI application.

`create_admin_app` makes a FastAPI application that can run on its own
(`beanie admin`) or be mounted into a site. Pages are Jinja2 templates with
autoescape on, assets are served from the package, and everything is reached
through `beanie.platform.access`, so limits and database privileges apply.

There are three ways to run it, and they differ only in how a person is
recognised: local (one person, the start key), server (a login with the
users of the service collection) and embedded (the host site decides).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import secrets
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError
from pymongo.uri_parser import parse_uri

from beanie._encryption._keys import keys_from_env
from beanie._encryption._rows import registered_keys
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._odm.privileges import Privileges, probe
from beanie._odm.utils.error_text import log_text, scrub_public_text
from beanie._probes import ALIVE, ready_answer
from beanie._rights import Right
from beanie._sensitive import SensitivityIndex
from beanie._time import utcnow
from beanie.auth import PasswordHasher, Secrets, Throttle
from beanie.auth.csrf import csrf_token
from beanie.database import Database
from beanie.documents import Document
from beanie.exceptions import (
    AccessError,
    AdminSettingsError,
    AuthUnavailableError,
    CollectionNotInitializedError,
    ExternalError,
    PanelRefusalError,
    ViewNotInitializedError,
)
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access import describe_error
from beanie.platform.access._accounts import (
    MAX_SPAN_DAYS,
    Accounts,
)
from beanie.platform.access._audit import stderr_audit
from beanie.platform.access._collection_rules import (
    CollectionRules,
    hooks_on,
    merge_rules,
    warn_unmatched,
    warn_unmodeled,
)
from beanie.platform.access._connect import pick_database, uses_credentials
from beanie.platform.access._journal import (
    Actor,
    JournalStore,
    journal_collection,
)
from beanie.platform.access._principal import Principal
from beanie.platform.access._role import check_notebook_login
from beanie.platform.access._saved_queries import (
    ReaderStores,
    ServiceBacking,
)
from beanie.platform.access._service import (
    CollectionInfo,
    DataService,
)
from beanie.platform.access._settings import (
    Count,
    DoorSettings,
    build_journal,
)
from beanie.platform.admin._account_pages import add_account_routes
from beanie.platform.admin._action_pages import add_action_routes
from beanie.platform.admin._analysis_pages import add_analysis_routes
from beanie.platform.admin._assistant_off import add_assistant_off_routes
from beanie.platform.admin._common import (
    collection_rows,
    who,
)
from beanie.platform.admin._database_pages import add_database_routes
from beanie.platform.admin._edit_pages import EditPages, add_edit_routes
from beanie.platform.admin._features import (
    assistant_off,
    notebook_off,
)
from beanie.platform.admin._guard import (
    ERRORS,
    collection_guard,
    error_handler,
    refusal_handler,
    validation_error_handler,
)
from beanie.platform.admin._inline_edit import add_inline_routes
from beanie.platform.admin._key_pages import add_key_routes
from beanie.platform.admin._key_vault import MemoryKeyVault, MongoKeyVault
from beanie.platform.admin._keys import ProviderKeys
from beanie.platform.admin._markdown import render_markdown
from beanie.platform.admin._models import ModelAdmin, ModelCatalog
from beanie.platform.admin._notebook_models import notebook_models
from beanie.platform.admin._notebook_pages import add_notebook_routes
from beanie.platform.admin._notebook_setup import (
    _log_direct_holders,
    _set_up_extras,
)
from beanie.platform.admin._notebook_setup import (
    notebook_right_check as notebook_right_check,
)
from beanie.platform.admin._notebooks import NotebookShelf, chart_html
from beanie.platform.admin._numbers import grouped_html, plain_number
from beanie.platform.admin._pages import add_browse_routes
from beanie.platform.admin._panel_sessions import (
    PanelSessions,
    SessionSettings,
    check_login_url,
)
from beanie.platform.admin._query_pages import add_query_routes
from beanie.platform.admin._schema_pages import add_schema_routes
from beanie.platform.admin._security import (
    HEADERS,
    SCOPE_CSRF,
    SCOPE_PRINCIPAL,
    Authenticator,
    Guard,
    KeyAuth,
    store_tag,
)
from beanie.platform.admin._sessions import SessionAuth, admin_secrets
from beanie.platform.admin._shell import (
    ShellCache,
    add_jump_routes,
    asset_version,
    hostport,
    saved_nav,
    viewer_of,
)
from beanie.platform.admin.embedded import CallableAuth, Resolver
from beanie.platform.explore._store import QueryStore

if TYPE_CHECKING:
    from beanie.platform.access._policy import Policy
    from beanie.platform.admin._chat_store import ChatStore

PACKAGE = Path(str(resources.files("beanie.platform.admin")))
# the script and the style of the one chart engine, served beside the files of
# the panel (the policy of the panel is 'self' for both)
CHARTS_STATIC = Path(str(resources.files("beanie.charts"))) / "static"
MODE_LABELS = {
    Mode.FULL: "full access",
    Mode.NO_DELETE: "edit, no delete",
    Mode.READ_ONLY: "read only",
}


class SafeStaticFiles(StaticFiles):
    """Static files that answer an odd path with 404, never with an error."""

    async def get_response(self, path: str, scope: Any) -> Response:
        try:
            return await super().get_response(path, scope)
        except (ValueError, OSError) as error:
            raise HTTPException(status_code=404) from error


ChatTtl = Annotated[
    dt.timedelta,
    Field(gt=dt.timedelta(0), le=dt.timedelta(days=MAX_SPAN_DAYS)),
]


class AdminConfig(DoorSettings):
    """
    What the panel needs to know.

    `run` is "local" (one person, the start `key`), "server" (a login, needs
    the `secret` of the deployment) or "embedded" (the host site decides who
    is logged in, needs its own `secret` for the CSRF tokens). `mode` is the
    most the panel may do for anyone; a role can only lower it.

    `notebook` is the notebook mode: "off", "local" or "container". The
    default is "local" when the panel runs locally (one person, their own
    machine) and "off" in the other modes. True means "local" and False means
    "off". "container" runs every notebook in an isolated container with no
    network and no credential, started by the notebook runner at
    `notebook_runner` (an address such as `unix:/run/user/1000/runner.sock`
    or `http://127.0.0.1:8400`; `notebook_runner_token` is the secret the
    panel and the runner share); the cells read the database through one
    relay with the notebook login, and a fence in the notebook limits what
    they read to what the role of the person may read (a fence for people who
    use the notebook as meant, not a security border: see "The rights
    fence" in the notebook security page). "local" opens a notebook that is code
    execution with the rights of the panel; it runs only in the local run mode and reads
    with `notebook_uri` when that is set, else with the connection of the
    panel. Only administrators of the full mode may use it. Every cell run is written to the edit log, with the
    person, the time and a hash of the code. `notebook_timeout` is how many
    seconds one cell may run. `assistant` turns the chat assistant
    on or off in the same way: on in the local mode, off in the others until
    the operator turns it on. `mcp_url` is the public address of the MCP server
    of this deployment; the snippet of a new token shows it, so a person can
    paste the snippet into a client as it is.

    The policy is the same as the one of the MCP server: `select_names`,
    `select_prefixes`, `exclude_names` and `exclude_prefixes` choose and hide
    collections, `default_limit` and `max_limit` set the page of
    a read, `max_time_ms` the time limit of every query, and `max_scan_docs`
    refuses a query that reads all of a collection larger than that. A role
    only adds to them: it can hide more and lower the mode, never show or
    allow more.
    """

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, arbitrary_types_allowed=True
    )

    key: str = Field(default="", repr=False)
    # the panel is for a person who sees the count first: the cap of one write
    # is higher than an agent's, set the same way
    mode: Mode = Mode.FULL
    max_affected: Count = 1000
    title: str = Field(default="Beanie admin", min_length=1)
    secret: str | Secrets | None = Field(default=None, repr=False)
    secure_cookies: bool = True
    # how long a session of the admin panel lasts (idle 30 minutes, 10
    # hours at most) and the SameSite of its cookie
    session: SessionSettings = Field(default_factory=SessionSettings)
    # a password hasher the caller gives: None is the default policy of the
    # accounts. Not printed and not dumped: it is code, not text.
    hasher: SkipJsonSchema[PasswordHasher | None] = Field(
        default=None, repr=False, exclude=True
    )
    connect_timeout_ms: int = 5_000
    notebook: NotebookMode | None = None
    notebook_runner: str | None = None
    # several runners: a list of addresses, a person always goes to the same
    # one; `notebook_runner` is a list of one
    notebook_runners: tuple[str, ...] = ()
    # one token for each runner, in the same order; empty: the one
    # `notebook_runner_token` opens every runner
    notebook_runner_tokens: tuple[str, ...] = Field(default=(), repr=False)
    notebook_runner_token: str | None = Field(
        default=None, repr=False
    )  # the panel to the runner
    notebook_gateway_token: str | None = Field(
        default=None, repr=False
    )  # the runner to the panel
    notebook_gateway: str = (
        "127.0.0.1:8401"  # where the runner calls the panel
    )
    notebook_uri: str | None = Field(default=None, repr=False)
    # The image of the container notebook: None or "default" has no classes of
    # the application; another name is an image of the operator that holds the
    # real classes.
    notebook_image: str | None = None
    notebook_timeout: float = 600.0
    # where the notebooks of a person are kept: in the local run mode a
    # folder of .ipynb files, by default ~/.beanie/notebooks; in the shared
    # modes a collection `<service_collection>_notebooks`
    notebook_folder: str | None = None
    # keep the result of a cell that read a sensitive or an unknown
    # collection, or that was run by a process that cannot tell what it read;
    # off: such a result is shown, never stored
    store_sensitive_outputs: bool = False
    # remove the stored result of a cell after this many days (None: never);
    # the code stays
    output_retention_days: int | None = None
    notebook_limits: NotebookLimits = Field(default_factory=NotebookLimits)
    # The logins the runners hold: name to "may reach a collection that holds
    # sensitive data" (decides whether a result of that login is stored). A
    # role names one of them; the runner refuses a name it does not hold.
    notebook_logins: Mapping[str, bool] = Field(default_factory=dict)
    assistant: bool | None = None
    assistant_auto_limit: int = Field(default=10, ge=1)
    # how long a chat of the assistant is kept without use; then it is gone
    assistant_chat_ttl: ChatTtl = dt.timedelta(hours=1)
    mcp_url: str | None = None
    login_url: str | None = None
    analysis_max_rows: int = 1000
    # new accounts that wait for approval: no limit unless set; a rejection
    # holds for `approval_rejected_days`; the role an approver is offered
    # first is `approval_default_role`
    max_waiting: int | None = None
    approval_days: int | None = None
    approval_rejected_days: int = 30
    approval_default_role: str = "viewer"

    def __init__(self, **data: Any) -> None:
        super().__init__(**data)
        self._check()

    def _check(self) -> None:
        """The rules pydantic cannot state: each is an `AdminSettingsError`
        with a code and a hint (the types are pydantic's business)."""
        for name in self.notebook_logins:
            try:
                check_notebook_login(name)
            except AccessError as problem:
                raise AdminSettingsError(
                    f"notebook_logins has a login name that is no name: "
                    f"{problem}",
                    hint=problem.beanie_hint,
                    code="notebook_logins",
                ) from problem
        if self.login_url is not None:
            check_login_url(self.login_url)


SCAN_WARN_DOCS = 100_000
# after a failed attempt to connect, the next one waits this long
RECONNECT_AFTER_SECONDS = 3.0


log = logging.getLogger("beanie.platform.admin")

DATABASE_DOWN = "the database did not answer"


@dataclass
class NotebookServices:
    """What the notebook side of the panel holds: the store of notebooks, why
    the notebook is off (if it is), the mode, the limits and the gateway of
    the container mode. `AdminState` keeps the five under their old names
    (`state.notebooks`, `state.notebook_mode`, ...) through properties."""

    notebooks: NotebookShelf | None = None
    off: str | None = None
    mode: NotebookMode = NotebookMode.OFF
    limits: NotebookLimits = field(default_factory=NotebookLimits)
    gateway: Any = None  # a NotebookGateway in the container mode


@dataclass
class AdminState:
    """The connection, made when first needed and made again after a failure."""

    config: AdminConfig = field(repr=False)
    uri: str | None = field(default=None, repr=False)
    database_name: str | None = None
    database: AsyncDatabase[Any] | None = None
    client: AsyncMongoClient[Any] | None = None
    privileges: Privileges | None = None
    error: str | None = None
    store: QueryStore = field(default_factory=QueryStore)
    readers: ReaderStores = field(init=False, repr=False)
    journal: JournalStore | None = None
    models: ModelCatalog = field(default_factory=ModelCatalog)
    notebook: NotebookServices = field(
        default_factory=NotebookServices, repr=False
    )
    # who is signed in, asked again at each data call
    authenticator: Authenticator | None = None
    keys: ProviderKeys = field(
        default_factory=lambda: ProviderKeys(MemoryKeyVault())
    )
    assistant_off: str | None = None
    _chat_store: ChatStore | None = None
    persist_saved: bool = False
    # the collections without a model that the log named at the last connect
    _unmodeled_said: frozenset[str] = frozenset()
    # a server with people of its own: saved queries know who is who
    know_people: bool = False
    shell: ShellCache = field(default_factory=ShellCache)
    _services: dict[Any, DataService] = field(default_factory=dict)
    # None: the accounts count wrong passwords in the database, so every
    # panel on that database shares the count
    limiter: Throttle | None = None
    _accounts: Accounts | None = None
    _panel_sessions: PanelSessions | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _closed: bool = False
    # when the last attempt to connect failed (seconds of `clock`): requests
    # that come soon after get the same answer and do not wait for another
    # timeout, one behind the other under the lock
    _failed_at: float | None = None
    clock: Callable[[], float] = time.monotonic

    @property
    def is_closed(self) -> bool:
        """Whether this admin state has been closed."""
        return self._closed

    @property
    def notebooks(self) -> NotebookShelf | None:
        """The store of notebooks (`self.notebook.notebooks`)."""
        return self.notebook.notebooks

    @notebooks.setter
    def notebooks(self, value: NotebookShelf | None) -> None:
        self.notebook.notebooks = value

    @property
    def notebook_off(self) -> str | None:
        """Why the notebook is off, or None."""
        return self.notebook.off

    @notebook_off.setter
    def notebook_off(self, value: str | None) -> None:
        self.notebook.off = value

    @property
    def notebook_mode(self) -> NotebookMode:
        """The notebook mode: off, local or container."""
        return self.notebook.mode

    @notebook_mode.setter
    def notebook_mode(self, value: NotebookMode) -> None:
        self.notebook.mode = value

    @property
    def notebook_limits(self) -> NotebookLimits:
        """The limits of a notebook run."""
        return self.notebook.limits

    @notebook_limits.setter
    def notebook_limits(self, value: NotebookLimits) -> None:
        self.notebook.limits = value

    @property
    def notebook_gateway(self) -> Any:
        """The gateway of the container mode, or None."""
        return self.notebook.gateway

    @notebook_gateway.setter
    def notebook_gateway(self, value: Any) -> None:
        self.notebook.gateway = value

    def rules(self) -> Mapping[str, CollectionRules]:
        """The rules of each collection: the config tables filled by the
        `ModelAdmin` of a model (`run_hooks`, `history_ttl`), one entry for
        both. A key set in both places is an `AccessError`."""
        code: dict[str, CollectionRules] = {}
        for name, view in self.models.views.items():
            given: dict[str, Any] = {
                key: value
                for key, value in (
                    ("run_hooks", view.admin.run_hooks or None),
                    ("history_ttl", view.admin.history_ttl),
                )
                if value is not None
            }
            if given:
                code[name] = CollectionRules.model_validate(given)
        return merge_rules(self.config.collections, code)

    async def _connect(self) -> bool:
        if self.privileges is not None:
            return True
        if (
            self._failed_at is not None
            and self.clock() - self._failed_at < RECONNECT_AFTER_SECONDS
        ):
            return False
        connected = await self._try_connect()
        self._failed_at = None if connected else self.clock()
        return connected

    async def _try_connect(self) -> bool:
        try:
            database = self.database
            if database is None:
                if self.uri is None:
                    raise AccessError(
                        "no database was given",
                        hint="Give the panel a database.",
                    )
                if self._closed:
                    self.client = None
                    self._closed = False
                self.client = self.client or AsyncMongoClient(
                    self.uri,
                    serverSelectionTimeoutMS=self.config.connect_timeout_ms,
                )
                database = pick_database(self.client, self.database_name)
                self.database = database
            # A probe that fails is read as "no limits", so first make sure
            # the server answers at all.
            await Database(database).ping()
            self.require_set_up()
            self.journal = build_journal(database, self.config, self.rules())
            if self.persist_saved and self.store.backing is None:
                # the saved queries are shared by every instance
                self.store.backing = ServiceBacking(
                    database,
                    self.config.service_collection,
                    directory=self._directory if self.know_people else None,
                )
            strict = self.uri is not None and uses_credentials(self.uri)
            self.privileges = await probe(database, strict=strict)
            await warn_unmatched(
                self.config.collections,
                database,
                self.models.views,
                select_names=self.config.select_names,
                select_prefixes=self.config.select_prefixes,
                exclude_names=self.config.exclude_names,
                exclude_prefixes=self.config.exclude_prefixes,
            )
            self._unmodeled_said = await warn_unmodeled(
                database,
                self.models.views,
                self.config.service_collection,
                self._unmodeled_said,
            )
            self.error = None
            return True
        except AccessError as error:
            self.error = error.message
        except (
            CollectionNotInitializedError,
            ViewNotInitializedError,
        ) as error:
            self.error = f"{error.message} {error.beanie_hint}"
        except PyMongoError as error:
            self.error = describe_error(error)
        except ExternalError as error:
            # the text of the driver (addresses of the members, the topology)
            # goes to the log of the operator, never to a page
            if self.error != DATABASE_DOWN:
                log.warning(
                    "the database cannot be reached: %s",
                    log_text(scrub_public_text(str(error))),
                )
            self.error = DATABASE_DOWN
        return False

    def __post_init__(self) -> None:
        self.readers = ReaderStores(self.store)

    async def saved_changed(self) -> None:
        """After a save or a delete of a person: the store that loads every
        query (the administrators') reads the database again at once, so it
        does not wait for its refresh time to see the change."""
        await self.store.refresh(0)

    def saved_store(self, request: Request) -> QueryStore:
        """The saved queries this person works with: the store the MCP server
        gives its clients (`ReaderStores`), by the person of the request."""
        viewer = viewer_of(request)
        return self.readers.of(viewer["user"], viewer["admin"])

    def connected_name(self) -> str | None:
        """The name of the database in use; None before the first connect."""
        return None if self.database is None else self.database.name

    def cookie_tag(self) -> str:
        """What tells this panel's cookies from those of another panel on the
        same host name: the database it serves and its service collection.
        Known before the first connect (the name given, or the one in the
        connection string), the same on every instance of the panel."""
        name = self.connected_name() or self.database_name
        if not name and self.uri is not None:
            name = _uri_database_name(self.uri)
        return store_tag(name or "", self.config.service_collection)

    def require_set_up(self) -> None:
        """A model that is not set up is refused with the hint."""
        for view in self.models.views.values():
            view.model.get_pymongo_collection()

    async def ensure_models_set_up(self) -> None:
        """Initialize any passed models that have not yet been set up via
        `init_beanie`, remaining completely idempotent when the host app
        already initialized them."""
        all_models = notebook_models(self)
        if not all_models:
            return
        uninitialized: list[type[Document]] = []
        existing_keys = None
        for model in all_models:
            try:
                model.get_pymongo_collection()
            except (CollectionNotInitializedError, ViewNotInitializedError):
                uninitialized.append(model)
            else:
                if existing_keys is None:
                    existing_keys = registered_keys(model)
        if not uninitialized:
            return
        database = self.database
        if database is None and self.uri is not None:
            if self._closed:
                self.client = None
                self._closed = False
            self.client = self.client or AsyncMongoClient(
                self.uri,
                serverSelectionTimeoutMS=self.config.connect_timeout_ms,
            )
            database = pick_database(self.client, self.database_name)
            self.database = database
        if database is None:
            return
        from beanie import init_beanie

        keys = existing_keys or keys_from_env()
        await init_beanie(
            database=database,
            document_models=list(uninitialized),
            keys=keys,
            skip_indexes=True,
            skip_search_indexes=True,
        )

    async def ping(self) -> None:
        """Ask the database whether it answers (`/ready`). Connects first
        when the panel has not yet; says why not when it cannot."""
        if self.database is None:
            async with self._lock:
                connected = await self._connect()
            if not connected or self.database is None:
                raise AccessError(
                    self.error or "the database is not connected",
                    hint="Connect the database first (init_beanie) and open the panel again.",
                )
        await Database(self.database).ping()

    def endpoint(self) -> str | None:
        """`host:port` of the database for the top bar. Never a login."""
        shown = hostport(self.uri)
        if shown is not None:
            return shown
        holder: Any = self.client or self.database
        try:
            client = (
                holder
                if isinstance(holder, AsyncMongoClient)
                else holder.client
            )
            address = next(
                iter(client.topology_description.server_descriptions())
            )
        except (StopIteration, AttributeError):
            return None  # no client, or not connected yet: no address then
        return f"{address[0]}:{address[1]}"

    def _policy(self, principal: Principal | None) -> Policy:
        config = self.config
        person = None
        if principal is not None:
            ns = self.non_sensitive()
            bound = (
                principal
                if principal.non_sensitive == ns
                else principal.model_copy(update={"non_sensitive": ns})
            )
            person = bound.effective
        return config.to_policy(person)

    def non_sensitive(self) -> frozenset[str]:
        """The collections of `Collections.NON_SENSITIVE`: no model of the
        catalog holds a `Sensitive[T]` field in them."""
        return SensitivityIndex.of(notebook_models(self)).non_sensitive()

    async def ensure(
        self,
        request: Request | None = None,
        *,
        actor: Actor | None = None,
    ) -> DataService | None:
        """
        The data service for the person asking, or None with `error` saying
        why not. People with the same policy share one service. Every
        write of the service is in the journal, with the door `actor`
        names (the panel by default).
        """
        principal = (
            request.scope.get(SCOPE_PRINCIPAL) if request is not None else None
        )
        async with self._lock:
            if not await self._connect() or self.database is None:
                return None
            key = (
                (principal.roles, principal.limit)
                if principal is not None
                else None
            )
            service = self._services.get(key)
            if service is None:
                rules = self.rules()
                service = DataService(
                    self.database,
                    self._policy(principal),
                    privileges=self.privileges,
                    audit=stderr_audit(),
                    journal=self.journal,
                    models={
                        name: view.model
                        for name, view in self.models.views.items()
                    },
                    run_hooks=hooks_on(rules),
                )
                self._services[key] = service
        if request is None:
            return service
        copy = service.for_request(
            user=who(request),
            actor=actor,
            journal=self.journal,
        )
        return copy

    async def names(self) -> dict[str, str]:
        """The current name of every person by id, for showing who did
        something: empty where the people are not this panel's own (a name
        is then shown as it was written)."""
        return await self._directory() if self.know_people else {}

    async def _directory(self) -> dict[str, str]:
        """Who is who, for the owners of the saved queries."""
        return await (await self.accounts()).directory()

    async def accounts(self) -> Accounts:
        """The users, roles and tokens of the service collection."""
        async with self._lock:
            if not await self._connect() or self.database is None:
                raise AccessError(
                    self.error or "the database cannot be reached",
                    hint="Check that the database runs and that the address is right.",
                )
            if self._accounts is None:
                found = Accounts(
                    self.database,
                    self.config.service_collection,
                    throttle=self.limiter,
                    hasher=self.config.hasher,
                    session_idle=self.config.session.idle,
                    session_absolute=self.config.session.absolute,
                )
                await found._start()  # the panel starts its own accounts
                self._accounts = found
            return self._accounts

    async def chat_store(self) -> ChatStore:
        """The store of the chats of the assistant: in memory in the local
        run (nothing is written to the database), the service collection in
        a server or an embedded run."""
        from beanie.platform.admin._chat_store import (
            MemoryChatStore,
            MongoChatStore,
        )

        ttl = self.config.assistant_chat_ttl
        async with self._lock:
            if self._chat_store is None:
                if self.config.run is RunMode.LOCAL:
                    self._chat_store = MemoryChatStore(ttl=ttl)
                else:
                    if not await self._connect() or self.database is None:
                        raise AccessError(
                            self.error or "the database cannot be reached",
                            hint="Check that the database runs and that the "
                            "address is right.",
                        )
                    self._chat_store = await MongoChatStore.open(
                        self.database, self.config.service_collection, ttl
                    )
            return self._chat_store

    async def panel_sessions(self) -> PanelSessions:
        """The sessions of the embedded panel, in the service collection."""
        async with self._lock:
            if not await self._connect() or self.database is None:
                raise AuthUnavailableError(
                    self.error or "the database cannot be reached",
                    hint="Try again in a moment; nobody was logged out.",
                    code="sessions_unavailable",
                )
            if self._panel_sessions is None:
                self._panel_sessions = PanelSessions(
                    self.database,
                    self.config.service_collection,
                    self.config.session,
                )
            return self._panel_sessions

    async def service_database(self) -> AsyncDatabase[Any]:
        """The service database, once it can be reached."""
        async with self._lock:
            if not await self._connect() or self.database is None:
                raise AccessError(
                    self.error or "the database cannot be reached",
                    hint="Try again in a moment.",
                )
            return self.database

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
            await asyncio.sleep(0)
            self._closed = True
            self.database = None
            self.privileges = None
            self.error = None
            self.journal = None
            self.store.backing = None
            self.readers = ReaderStores(self.store)
            self._services.clear()
            self._accounts = None
            self._panel_sessions = None
            self._chat_store = None
            self._failed_at = None
            self._lock = asyncio.Lock()


def _make_state(
    config: AdminConfig,
    uri: str | None,
    database: AsyncDatabase[Any] | None,
    database_name: str | None,
    auth: Resolver | None,
    limiter: Throttle | None,
    models: Sequence[type[Document]],
    registry: Mapping[type[Document], ModelAdmin | type[ModelAdmin]] | None,
) -> AdminState:
    """The state of the panel: its models, and where saved queries live."""
    state = AdminState(config, uri, database_name, database)
    if limiter is not None:
        state.limiter = limiter
    state.models = ModelCatalog.build(models, registry)
    state.persist_saved = (
        RunMode.EMBEDDED if auth is not None else config.run
    ) is not RunMode.LOCAL
    state.know_people = auth is None and config.run is RunMode.SERVER
    state._policy(None)  # a bad limit is an error now, not at the first page
    state.rules()  # a key set in the code and in the config, the same
    return state


def _make_authenticator(
    state: AdminState,
    config: AdminConfig,
    run: RunMode,
    auth: Resolver | None,
) -> Authenticator:
    """Who is asking: a session, the host's resolver, or the start key."""
    if run is RunMode.SERVER:
        if not config.secret:
            raise AdminSettingsError(
                "the server mode needs a secret",
                hint="Give the secret of the panel.",
            )
        return SessionAuth(
            state.accounts,
            config.secret,
            secure=config.secure_cookies,
            tag=state.cookie_tag(),
        )
    if run is RunMode.EMBEDDED:
        if auth is None or not config.secret:
            raise AdminSettingsError(
                "an embedded panel needs `auth` and a secret",
                hint="Give both: the `auth` and a secret.",
            )
        return CallableAuth(
            auth,
            config.secret,
            state.panel_sessions,
            config.session,
            login_url=config.login_url,
            tag=state.cookie_tag(),
        )
    return KeyAuth(config.key)


class PageRenderer:
    """Draws a page: the template, and what every page shows around it."""

    def __init__(
        self,
        state: AdminState,
        config: AdminConfig,
        authenticator: Authenticator,
        run: RunMode,
    ) -> None:
        self.state = state
        self.config = config
        self.authenticator = authenticator
        self.run = run
        self.templates = Jinja2Templates(directory=str(PACKAGE / "templates"))
        self.templates.env.filters["num"] = grouped_html
        self.templates.env.filters["plain"] = plain_number
        self.templates.env.filters["markdown"] = render_markdown
        self.templates.env.globals["chart_html"] = chart_html
        self.templates.env.globals["asset_v"] = asset_version

    async def side_list(
        self, request: Request
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]], bool]:
        """The collections and saved queries for the side list."""
        state = self.state
        nav: list[dict[str, Any]] = []
        saved: list[dict[str, str]] = []
        hidden_log = False
        service = await state.ensure(request)
        if service is None:
            return nav, saved, hidden_log
        try:
            names = await service.collection_names()
            shown = names
            nav = state.models.sections(shown)
            counts = await state.shell.counts(service, shown)
            for section in nav:
                for entry in section["entries"]:
                    entry["count"] = counts.get(entry["name"], "")
            store = state.saved_store(request)
            await store.refresh()
            saved = saved_nav(request, store, set(shown))
            hidden_log = await state.shell.log_exists(
                service.database,
                journal_collection(self.config.service_collection),
            )
        except (AccessError, PyMongoError, ExternalError):
            nav = []
        return nav, saved, hidden_log

    def csrf(self, request: Request) -> str:
        token = request.scope.get(SCOPE_CSRF)
        if token is not None:
            return str(token)
        if isinstance(self.authenticator, SessionAuth):
            return self.authenticator.public_csrf or ""
        return csrf_token(self.config.key)

    def links(self, principal: Principal | None) -> dict[str, Any]:
        """Whether the side list shows the assistant and the notebook."""
        state, run = self.state, self.run
        return {
            "assistant_link": assistant_off(state, run, principal) is None,
            "notebook_link": notebook_off(state, run, principal) is None,
        }

    async def count_waiting(self) -> int:
        """The people who wait for approval, for the menu of a holder."""
        from beanie.platform.access._approvals import Approvals

        database = self.state.database
        if database is None:
            return 0
        try:
            return await Approvals(
                database, self.config.service_collection
            ).count_waiting(now=utcnow())
        except PyMongoError:
            return 0

    async def __call__(
        self,
        request: Request,
        name: str,
        *,
        status: int = 200,
        fragment: bool = False,
        **context: Any,
    ) -> HTMLResponse:
        """A page. Pages also get the collections for the side list."""
        config, state = self.config, self.state
        base = request.scope.get("root_path", "").rstrip("/") + "/"
        principal: Principal | None = request.scope.get(SCOPE_PRINCIPAL)
        nav: list[dict[str, Any]] = []
        saved: list[dict[str, str]] = []
        hidden_log = False
        if not fragment and principal is not None:
            nav, saved, hidden_log = await self.side_list(request)
        return self.templates.TemplateResponse(
            request,
            name,
            {
                "title": config.title,
                "base": base,
                "csrf": self.csrf(request),
                "mode": config.mode,
                "mode_label": MODE_LABELS.get(config.mode, config.mode),
                "run": self.run,
                "principal": principal,
                "role_names": (
                    ", ".join(role.name for role in principal.roles)
                    if principal is not None
                    else ""
                ),
                "may_manage_users": bool(
                    principal and principal.holds(Right.MANAGE_USERS)
                ),
                "may_manage_roles": bool(
                    principal and principal.administrator
                ),
                "may_manage_tokens": bool(
                    principal and principal.holds(Right.MANAGE_TOKENS)
                ),
                "nav": nav,
                "saved_nav": saved,
                "hidden_log": hidden_log,
                "service_collection": config.service_collection,
                "db_host": state.endpoint(),
                "analysis_tab": isinstance(context.get("collection"), str),
                **self.links(principal),
                "current": context.get("collection"),
                "database": (
                    state.connected_name() if principal is not None else None
                ),
                **context,
            },
            status_code=status,
        )


def create_admin_app(
    config: AdminConfig,
    *,
    uri: str | None = None,
    database: AsyncDatabase[Any] | None = None,
    database_name: str | None = None,
    auth: Resolver | None = None,
    limiter: Throttle | None = None,
    models: Sequence[type[Document]] = (),
    registry: Mapping[type[Document], ModelAdmin | type[ModelAdmin]]
    | None = None,
) -> FastAPI:
    """
    The admin panel. Give a connection string (the panel connects and closes
    the connection itself) or a database that the host owns. Embedded in a
    site, give `auth`: a function of the request that returns the person.
    Give `models` (Beanie documents) and `registry` ({Model: ModelAdmin}) for
    the model mode: the panel then shows what the models declare and applies
    the options of the `ModelAdmin` classes. Any model not yet initialised via
    `init_beanie` is initialised automatically during the panel lifespan
    against the configured database or `uri`, while already-initialised models
    are left untouched.
    """
    if auth is not None and config.run is not RunMode.EMBEDDED:
        raise AdminSettingsError(
            'auth= is for run="embedded"',
            hint="Give AdminConfig(run=RunMode.EMBEDDED, secret=...) with auth.",
        )
    if config.run is RunMode.EMBEDDED:
        _require_embedded_database(uri, database, database_name)
    state = _make_state(
        config,
        uri,
        database,
        database_name,
        auth,
        limiter,
        models,
        registry,
    )
    run = config.run
    config = _with_start_key(state, config, run)
    install_assistant = _set_up_extras(state, config, uri, run)
    authenticator = _make_authenticator(state, config, run, auth)
    state.authenticator = authenticator
    if run is not RunMode.LOCAL:
        # the secret is there: the authenticator of a shared mode needs it
        state.keys = ProviderKeys(
            MongoKeyVault(
                state.service_database,
                config.service_collection,
                admin_secrets(config.secret or ""),
            )
        )
    render = PageRenderer(state, config, authenticator, run)
    app = _make_app(state, config, uri, run, authenticator, render)
    _add_plain_routes(app, state, render)
    _add_feature_routes(
        app, state, render, run, authenticator, install_assistant
    )
    _add_status_route(app, state)
    return app


@asynccontextmanager
async def admin_lifespan(panel: FastAPI) -> AsyncIterator[None]:
    """
    Open and close what a panel needs while the host app runs: the notebook
    store and its gateway, and the connection that `uri=` made. Starlette
    never runs the lifespan of an app that is mounted, so a host that mounts
    the panel calls this in its own lifespan:

        site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
        site.mount("/admin", panel)

    `create_admin_app` still returns a plain FastAPI app, which runs the same
    lifespan itself when it is served on its own.
    """
    async with panel.router.lifespan_context(panel):
        yield


def _uri_database_name(uri: str) -> str | None:
    text = uri.strip()
    if text.lower().startswith("mongodb+srv://"):
        text = "mongodb://" + text[len("mongodb+srv://") :]
    try:
        name: str | None = parse_uri(text, warn=False)["database"]
    except (PyMongoError, ValueError) as error:
        raise AdminSettingsError(
            "invalid connection string for the embedded panel",
            hint=(
                'Pass a valid MongoDB URI (for example "mongodb://localhost/shop"), '
                "or pass database=."
            ),
        ) from error
    return name


def _require_embedded_database(
    uri: str | None,
    database: AsyncDatabase[Any] | None,
    database_name: str | None,
) -> None:
    if database is not None:
        return
    if uri is None:
        raise AdminSettingsError(
            "no database was given for the embedded panel",
            hint=(
                "Give database=, or uri= with a database name "
                '(for example "mongodb://localhost/shop"), or '
                "pass database_name= with uri=."
            ),
        )
    if not (
        database_name and database_name.strip()
    ) and not _uri_database_name(uri):
        raise AdminSettingsError(
            "no database: no name was given and the connection string has none",
            hint=(
                "Give uri= with a database name "
                '(for example "mongodb://localhost/shop"), '
                "pass database_name=, or pass database=."
            ),
        )


def _with_start_key(
    state: AdminState, config: AdminConfig, run: RunMode
) -> AdminConfig:
    """The config with a start key: the local mode never runs without one."""
    if run is RunMode.LOCAL and not config.key:
        # never without a key: a random one is made and printed, as Jupyter
        # does with its token, and the address to open is shown with it
        config = config.model_copy(update={"key": new_key()})
        state.config = config
        print(
            "Beanie admin: no key was given, so a random one was made.\n"
            f"Open the panel with ?key={config.key} added to its address.",
            file=sys.stderr,
        )
    return config


def _lifespan_of(
    state: AdminState, config: AdminConfig, uri: str | None
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        stop_gateway = None
        if state.notebook_gateway is not None:
            from beanie.platform.admin import (
                _notebook_container as notebook_container,
            )

            stop_gateway = await notebook_container.serve_gateway(
                state.notebook_gateway.app(), config.notebook_gateway
            )
        if state.notebooks is not None:
            await state.notebooks.open()
            if state.notebook_mode is NotebookMode.CONTAINER:
                await _log_direct_holders(state)
        try:
            await state.ensure_models_set_up()
            state.require_set_up()
            yield
        finally:
            if stop_gateway is not None:
                await stop_gateway()
            if state.notebooks is not None:
                await state.notebooks.close()
            if uri is not None:
                await state.close()

    return lifespan


def _make_app(
    state: AdminState,
    config: AdminConfig,
    uri: str | None,
    run: RunMode,
    authenticator: Any,
    render: PageRenderer,
) -> FastAPI:
    """The FastAPI app with the guard, the middleware, the error handlers and
    the static files; no route of the panel yet."""
    guard = collection_guard(state, render)
    app = FastAPI(
        title=config.title,
        lifespan=_lifespan_of(state, config, uri),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(guard)],
    )
    app.state.admin = state
    app.state.start_key = config.key if run is RunMode.LOCAL else None
    app.state.run = run
    app.state.panel_guard = guard
    app.add_exception_handler(PanelRefusalError, refusal_handler)
    app.add_exception_handler(
        RequestValidationError, validation_error_handler(render)
    )
    for kind in ERRORS:
        app.add_exception_handler(kind, error_handler(render))
    app.add_middleware(
        Guard,
        auth=authenticator,
        allowed_hosts=config.hosts(),
        loopback_only=config.run is RunMode.LOCAL,
        # The server mode owns its address, so it may pin it to HTTPS. In the
        # embedded mode the site decides, and in the local mode there is none.
        hsts=run is RunMode.SERVER and config.secure_cookies,
        limits=config.notebook_limits,
    )

    @app.exception_handler(Exception)
    def crashed(request: Request, error: Exception) -> JSONResponse:
        # Raised errors are answered outside the middleware, so the answer
        # carries the security headers itself and says nothing about the cause
        # to the person; the cause goes to the log of the operator.
        log.error(
            "the panel hit an unexpected error on %s %r",
            request.method,
            request.url.path,
            exc_info=error,
        )
        response = JSONResponse(
            {"error": "the panel hit an unexpected error"}, status_code=500
        )
        for name, value in HEADERS:
            response.headers[name.decode()] = value.decode()
        response.headers["cache-control"] = "no-store"
        return response

    # before "/static", which would answer the whole folder as a 404
    app.mount(
        "/static/charts",
        SafeStaticFiles(directory=str(CHARTS_STATIC)),
        name="charts",
    )
    app.mount(
        "/static",
        SafeStaticFiles(directory=str(PACKAGE / "static")),
        name="static",
    )
    return app


def _policy_empty_reason(config: AdminConfig) -> str | None:
    """Explain why the home page shows no collections when policy filters are active."""
    parts = [
        f"{key} = {', '.join(values)}"
        for key, values in (
            ("select_names", config.select_names),
            ("select_prefixes", config.select_prefixes),
            ("exclude_names", config.exclude_names),
            ("exclude_prefixes", config.exclude_prefixes),
        )
        if values
    ]
    if not parts:
        return None
    return (
        f"The policy of this panel shows no collection ({'; '.join(parts)})."
    )


def _add_plain_routes(
    app: FastAPI, state: AdminState, render: PageRenderer
) -> None:
    """/health, /ready and the index page."""

    @app.get("/health", include_in_schema=False)
    async def health() -> JSONResponse:
        return JSONResponse(ALIVE, headers={"cache-control": "no-store"})

    @app.get("/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        status, body = await ready_answer(state.ping)
        return JSONResponse(
            body, status_code=status, headers={"cache-control": "no-store"}
        )

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        service = await state.ensure(request)
        collections: list[CollectionInfo] = []
        problem = state.error
        if service is not None:
            try:
                collections = await service.collections()
            except (AccessError, PyMongoError) as error:
                problem = describe_error(error)
        rows = collection_rows(state, collections)
        if service is not None and rows:
            counts = await state.shell.counts(
                service, [row["name"] for row in rows]
            )
            for row in rows:
                row["count"] = counts.get(row["name"], "")
        else:
            for row in rows:
                row["count"] = ""
        empty_reason = (
            _policy_empty_reason(state.config)
            if not rows and state.models.views
            else None
        )
        return await render(
            request,
            "index.html",
            database=service.database.name if service else state.database_name,
            collections=rows,
            empty_reason=empty_reason,
            problem=problem,
        )


def _add_feature_routes(
    app: FastAPI,
    state: AdminState,
    render: PageRenderer,
    run: RunMode,
    authenticator: Any,
    install_assistant: Any,
) -> None:
    add_browse_routes(app, state, render)
    add_database_routes(app, state, render)
    add_schema_routes(app, state, render)
    add_query_routes(app, state, render)
    add_edit_routes(app, state, render)
    add_inline_routes(app, EditPages(state, render))
    add_action_routes(app, state, render)
    add_analysis_routes(app, state, render)
    add_notebook_routes(app, state, render, run)
    add_jump_routes(app, state, render)
    add_key_routes(app, state, render, run)
    (install_assistant or add_assistant_off_routes)(app, state, render, run)
    if run is RunMode.SERVER and isinstance(authenticator, SessionAuth):
        add_account_routes(app, state, render, authenticator)


def _add_status_route(app: FastAPI, state: AdminState) -> None:
    @app.get("/api/v1/status")
    async def status(request: Request) -> JSONResponse:
        service = await state.ensure(request)
        if service is None:
            return JSONResponse(
                {"connected": False, "error": state.error}, status_code=503
            )
        policy = service.policy
        # the mode the person works in: the setting is the ceiling, their
        # roles may be lower
        mode = (
            min(policy.mode, policy.person.top_mode())
            if policy.person is not None
            else policy.mode
        )
        return JSONResponse(
            {
                "connected": True,
                "database": service.database.name,
                "mode": mode.value,
                "restricted": service.privileges.restricted,
            }
        )


def new_key() -> str:
    """A fresh start key: 32 random bytes as url safe text."""
    return secrets.token_urlsafe(32)

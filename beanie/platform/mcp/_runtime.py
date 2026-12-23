"""
Running the server: configuration, connection and transports.

There are two ways to run it. Local (the default) is one person at their own
machine: stdio, or HTTP on loopback. It needs no login, keeps nothing in the
database and writes no files; saved queries live in memory and the audit goes
to stderr. Server is a shared deployment over HTTP: every client has a token,
a token belongs to a user with a role, and users, roles and tokens live in a
service collection in the database.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Any

from pydantic import AfterValidator, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import RunMode
from beanie._net import is_loopback
from beanie._odm.privileges import Privileges, probe
from beanie._odm.utils.class_names import refuse_same_class_names
from beanie._probes import Ping, Probes
from beanie._sensitive import SensitivityIndex
from beanie._serving import http_config
from beanie.auth import PasswordHasher
from beanie.database import Database
from beanie.documents import Document
from beanie.exceptions import McpSettingsError
from beanie.platform.access._accounts import (
    Accounts,
)
from beanie.platform.access._audit import AuditSink, stderr_audit
from beanie.platform.access._collection_rules import (
    hooks_on,
    warn_unmatched,
    warn_unmodeled,
)
from beanie.platform.access._connect import pick_database, uses_credentials
from beanie.platform.access._journal import (
    Actor,
)
from beanie.platform.access._principal import Principal
from beanie.platform.access._role import (
    LOCAL_ROLE,
    AccessRole,
    Effective,
    effective,
)
from beanie.platform.access._saved_queries import (
    ReaderStores,
    ServiceBacking,
)
from beanie.platform.access._service import (
    DataService,
)
from beanie.platform.access._settings import (
    DoorSettings,
    build_journal,
)
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp._router import (
    CACHE_SECONDS,
    MAX_FAILED_CHECKS,
    PrincipalRouter,
)
from beanie.platform.mcp._toolbox import Toolbox


def _not_embedded(run: RunMode) -> RunMode:
    if run is RunMode.EMBEDDED:
        raise McpSettingsError(
            "the MCP server has no embedded run. Use RunMode.LOCAL or "
            "RunMode.SERVER; the embedded run is for the admin panel inside "
            "a host site.",
            hint="Pass run=RunMode.LOCAL or run=RunMode.SERVER.",
        )
    return run


McpRun = Annotated[RunMode, AfterValidator(_not_embedded)]


class McpConfig(DoorSettings):
    """The settings of the MCP server. Checked when it is made (a setting is
    a frozen pydantic model that refuses unknown keys); the server only reads
    it. The limits, the visible collections and the journal are the settings
    the panel has too (`PolicySettings`, `JournalSettings`)."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, arbitrary_types_allowed=True
    )

    run: McpRun = RunMode.LOCAL
    # a password hasher the caller gives: None is the default policy of the
    # accounts. Not printed and not dumped: it is code, not text.
    hasher: SkipJsonSchema[PasswordHasher | None] = Field(
        default=None, repr=False, exclude=True
    )
    # the rights of the local run: a role; by default View
    # and Query on every collection
    local_role: AccessRole = Field(default_factory=lambda: LOCAL_ROLE)


def resolve_run(run: RunMode, transport: str, host: str) -> RunMode:
    """
    The way to run, or an error saying why not.

    Server mode needs HTTP (stdio has no way to log in). Local mode on an
    address other than loopback would let anyone who can reach it use the
    database, so it is refused.
    """
    if run is RunMode.SERVER:
        if transport != "http":
            raise McpSettingsError(
                "--run server needs --transport http",
                hint="Add `--transport http`.",
            )
        return run
    if run is not RunMode.LOCAL:
        raise McpSettingsError(
            f"the MCP server does not support run {run!r}",
            hint="Use RunMode.LOCAL or RunMode.SERVER.",
        )
    if transport == "http" and not is_loopback(host):
        raise McpSettingsError(
            f"local mode on {host} would let anyone who can reach the port "
            "use the database; listen on 127.0.0.1, or use --run server "
            "(users with tokens)",
            hint="For example `--host 127.0.0.1`.",
        )
    return run


def policy_for(
    server: McpConfig, principal: Principal
) -> tuple[McpConfig, str | None]:
    """
    The configuration one client gets, and a note when its mode was lowered.

    The mode is the narrowest of the server, the roles of the person and the
    token; which collections and rights it holds is the merge of the roles
    (`Principal.effective`), which the data service reads.
    """
    ceiling = server.mode
    person = principal.effective
    wanted = (
        person.limit.mode if person.limit is not None else person.top_mode()
    )
    mode = min(ceiling, person.top_mode(), wanted)
    note = None
    if mode < wanted:
        why = "the server mode" if mode == ceiling else "your roles"
        note = (
            f"the mode of your token is {wanted.value}, lowered to "
            f"{mode.value} by {why}"
        )
    return server.model_copy(update={"mode": mode}), note


# -------------------------------------------------------------- the session


class Session:
    """One connection to the database, shared by every toolbox built on it."""

    def __init__(
        self,
        database: AsyncDatabase[Any],
        privileges: Privileges,
        audit: AuditSink,
        store: QueryStore,
        config: McpConfig,
        models: Sequence[type[Document]] = (),
    ) -> None:
        self.database = database
        refuse_same_class_names(models)
        self.models = {model.__name__: model for model in models}
        self.privileges = privileges
        self.audit = audit
        self.store = store
        self.readers = ReaderStores(store)
        self.config = config
        # the same journal factory as the panel: the database in a server
        # run, the memory of the process in the local run (user None)
        self.journal = build_journal(database, config, config.collections)
        self.accounts = Accounts(
            database, config.service_collection, hasher=config.hasher
        )
        if isinstance(store.backing, ServiceBacking):
            store.backing.directory = self.accounts.directory

    async def ping(self) -> None:
        """Ask the database whether it answers (`/ready`)."""
        await Database(self.database).ping()

    def non_sensitive(self) -> frozenset[str]:
        """The collections whose models hold no sensitive field: the one
        index every merge of roles reads."""
        return SensitivityIndex.of(self.models.values()).non_sensitive()

    def local_toolbox(self, *, auth: str | None = None) -> Toolbox:
        """
        The tools of the local run, which has no login: its rights are the
        role `local_role` of the config (View and Query on every collection
        by default). The database user stays the ceiling (the service
        intersects with what it may really do).
        """
        person = effective(
            [self.config.local_role], non_sensitive=self.non_sensitive()
        )
        return self.toolbox(
            self.config.model_copy(update={"mode": person.top_mode()}),
            auth=auth,
            person=person,
            principal=Principal.owner(source="mcp"),
        )

    def toolbox(
        self,
        config: McpConfig | None = None,
        *,
        user: str | None = None,
        owner_name: str | None = None,
        auth: str | None = None,
        mode_note: str | None = None,
        admin: bool = False,
        owner: str | None = None,
        principal: Principal | None = None,
        person: Effective | None = None,
        token: str | None = None,
    ) -> Toolbox:
        """
        The tools for one policy: the server's, or one client's. `person` is
        what the roles and the token of the client hold (never more than the
        mode).
        """
        config = config or self.config
        service = DataService(
            self.database,
            config.to_policy(person),
            privileges=self.privileges,
            audit=self.audit,
            user=user,
            run_hooks=hooks_on(config.collections),
            models={
                name: model
                for model in self.models.values()
                if (name := model.beanie_model.collection_name)
            },
            journal=self.journal,
            actor=Actor(via="mcp", token=token),
        )
        return Toolbox(
            service,
            store=self.readers.of(owner, admin),
            auth=auth or config.run,
            models=self.models,
            mode_note=mode_note,
            owner_name=owner_name,
            admin=admin,
            owner=owner,
            principal=principal,
        )


@asynccontextmanager
async def open_session(
    uri: str,
    database: str | None,
    config: McpConfig,
    *,
    timeout_ms: int = 10_000,
    models: Sequence[type[Document]] = (),
) -> AsyncIterator[Session]:
    """
    Connect and find out what the database user may do.

    Give `models` (Beanie documents) for the model mode: the tools then know
    them, the same words as `create_admin_app`. They must be initialised
    (`init_beanie`) by the host: the library never does it, and a model that
    is not set up is refused with a hint (`CollectionNotInitializedError`).
    """
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        uri, serverSelectionTimeoutMS=timeout_ms
    )
    try:
        target = pick_database(client, database)
        for model in models:
            model.get_pymongo_collection()  # refuses a model not set up
        modeled = [
            name for m in models if (name := m.beanie_model.collection_name)
        ]
        await warn_unmatched(
            config.collections,
            target,
            modeled,
            select_names=config.select_names,
            select_prefixes=config.select_prefixes,
            exclude_names=config.exclude_names,
            exclude_prefixes=config.exclude_prefixes,
        )
        await warn_unmodeled(target, modeled, config.service_collection)
        session = Session(
            target,
            await probe(target, strict=uses_credentials(uri)),
            stderr_audit(),
            QueryStore(
                backing=ServiceBacking(target, config.service_collection)
                if config.run is RunMode.SERVER
                else None
            ),
            config,
            models,
        )
        # the server only reads its accounts (a login that cannot write is
        # fine), so it starts them without making indexes
        await session.accounts._start(indexes=False)
        yield session
    finally:
        await client.close()


@asynccontextmanager
async def open_toolbox(
    uri: str,
    database: str | None,
    config: McpConfig,
    *,
    timeout_ms: int = 10_000,
    models: Sequence[type[Document]] = (),
) -> AsyncIterator[Toolbox]:
    """Connect, find out what the database user may do, and build the tools."""
    async with open_session(
        uri,
        database,
        config,
        timeout_ms=timeout_ms,
        models=models,
    ) as session:
        yield session.toolbox()


# ------------------------------------------------------------- the transports


async def serve_stdio(toolbox: Toolbox) -> None:
    from mcp.server.stdio import stdio_server

    from beanie.platform.mcp._server import build_server

    server = build_server(toolbox)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def _http_config(
    app: Any,
    host: str,
    port: int,
    *,
    proxy_headers: bool = False,
    forwarded_allow_ips: str | None = None,
) -> Any:
    return http_config(
        app,
        host=host,
        port=port,
        log_level="warning",
        # the client address comes from a forwarded header only when the
        # request comes from a proxy that is named; never from anyone else
        proxy_headers=proxy_headers,
        forwarded_allow_ips=forwarded_allow_ips,
    )


async def serve_http(
    toolbox: Toolbox,
    host: str,
    port: int,
    *,
    ping: Ping,
    allowed_hosts: Sequence[str] = (),
    proxy_headers: bool = False,
    forwarded_allow_ips: str | None = None,
) -> None:
    """Local HTTP, on loopback only (see `resolve_run`). `/health` and
    `/ready` are answered before the MCP application; `ping` asks the
    database."""
    import uvicorn

    from beanie.platform.mcp._server import http_app

    app = Probes(
        http_app(toolbox, host=host, allowed_hosts=allowed_hosts), ping
    )
    server = uvicorn.Server(
        _http_config(
            app,
            host,
            port,
            proxy_headers=proxy_headers,
            forwarded_allow_ips=forwarded_allow_ips,
        )
    )
    await server.serve()


def server_router(
    session: Session,
    config: McpConfig,
    host: str,
    *,
    cache_seconds: float = CACHE_SECONDS,
    max_failed_checks: int = MAX_FAILED_CHECKS,
) -> PrincipalRouter:
    """The router of a server: a token in, an application of its own out."""
    from beanie.platform.mcp._server import http_app

    def build(principal: Principal) -> Any:
        client_config, note = policy_for(config, principal)
        if note:
            logging.getLogger("beanie.platform.mcp").warning(
                'user "%s", token "%s": %s',
                principal.name,
                principal.token,
                note,
            )
        toolbox = session.toolbox(
            client_config,
            user=principal.person_key,
            owner_name=principal.name,
            auth=RunMode.SERVER,
            mode_note=note,
            admin=principal.administrator,
            owner=principal.user_id,
            principal=principal,
            person=principal.effective,
            token=principal.token,
        )
        return http_app(toolbox, host=host, allowed_hosts=config.hosts())

    return PrincipalRouter(
        session.accounts,
        build,
        non_sensitive=session.non_sensitive(),
        cache_seconds=cache_seconds,
        max_failed_checks=max_failed_checks,
    )


async def serve_http_server(
    session: Session,
    config: McpConfig,
    host: str,
    port: int,
    *,
    proxy_headers: bool = False,
    forwarded_allow_ips: str | None = None,
) -> None:
    """Serve a shared deployment: a token and a policy for every client."""
    import uvicorn

    # `/health` and `/ready` come before the token check
    app = Probes(server_router(session, config, host), session.ping)
    server = uvicorn.Server(
        _http_config(
            app,
            host,
            port,
            proxy_headers=proxy_headers,
            forwarded_allow_ips=forwarded_allow_ips,
        )
    )
    await server.serve()

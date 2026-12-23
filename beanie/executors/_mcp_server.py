"""`beanie mcp`: serve a database to MCP clients."""

from __future__ import annotations

import asyncio
from typing import TypeVar

import click
from pydantic import ValidationError

from beanie._env_names import DB_ENV_NAMES
from beanie._modes import Mode, RunMode
from beanie._odm.utils.error_text import with_hint
from beanie._optional import require
from beanie._rights import DATA_RIGHTS, Right
from beanie._rights_patterns import matchers_from
from beanie.exceptions import AccessError, BeanieError
from beanie.executors import _common as common
from beanie.executors._accounts import role_group, token_group, user_group
from beanie.executors._common import (
    DEFAULT_PROXY_HEADERS,
    MODE_WORDS,
    RUN_WORDS,
    Connection,
    check_network_start,
    connection_options,
    guarded,
    keys_options,
    missing_package_text,
    require_models_or_stop,
    resolve_keys,
    resolve_uri,
)
from beanie.executors._config import (
    CONFIG_ENV,
    OPERATIONAL,
    SERVER_SETTINGS,
    ConfigSpec,
    admin_config_spec,
    config_value,
    operational_options,
    read_config,
    sections_of,
    shared_settings,
)
from beanie.executors._history import history_group
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._role import (
    COLLECTIONS_CHOICES,
    LOCAL_ROLE,
    AccessRole,
    parse_collections,
    refuse_blind_writes,
)

_T = TypeVar("_T")

# What the config file may set. The top level keys are the ones that
# `beanie admin` has too; what only the server has lives in [mcp].
CONFIG_KEYS: dict[str, tuple[str, type]] = {
    "run": ("run_mode", str),
    "models": ("model_modules", list),
}
SERVER_KEYS: dict[str, tuple[str, type]] = {
    "transport": ("transport", str),
}
LOCAL_KEYS: dict[str, tuple[str, type]] = {
    "mode": ("local_mode", str),
    "collections": ("local_collections", str),
    "select_names": ("local_select_names", list),
    "select_prefixes": ("local_select_prefixes", list),
    "exclude_names": ("local_exclude_names", list),
    "exclude_prefixes": ("local_exclude_prefixes", list),
    "rights": ("local_rights", list),
}
CONFIG_SPEC = ConfigSpec(
    CONFIG_KEYS,
    sections={
        **sections_of(OPERATIONAL, SERVER_SETTINGS),
        "mcp": SERVER_KEYS,
        "mcp.local": LOCAL_KEYS,
    },
    choices={
        "run_mode": RUN_WORDS,
        "transport": ("stdio", "http"),
        "local_mode": MODE_WORDS,
        "local_collections": COLLECTIONS_CHOICES,
    },
    ignored=admin_config_spec,
)

_DATA_BY_VALUE = {r.value: r for r in DATA_RIGHTS}


def local_role_from_config(ctx: click.Context) -> AccessRole:
    """Build the local MCP run's `AccessRole` from `[mcp.local]`, or `LOCAL_ROLE`."""
    mode_text = config_value(ctx, "local_mode")
    collections_text = config_value(ctx, "local_collections")
    select_names = config_value(ctx, "local_select_names", ())
    select_prefixes = config_value(ctx, "local_select_prefixes", ())
    exclude_names = config_value(ctx, "local_exclude_names", ())
    exclude_prefixes = config_value(ctx, "local_exclude_prefixes", ())
    raw_rights = config_value(ctx, "local_rights")
    if (
        mode_text is None
        and collections_text is None
        and not select_names
        and not select_prefixes
        and not exclude_names
        and not exclude_prefixes
        and raw_rights is None
    ):
        return LOCAL_ROLE
    mode = Mode(mode_text) if mode_text is not None else LOCAL_ROLE.mode
    collections = (
        parse_collections(collections_text)
        if collections_text is not None
        else LOCAL_ROLE.collections
    )
    if raw_rights is None:
        rights: frozenset[Right] = frozenset(
            r for r in LOCAL_ROLE.rights if isinstance(r, Right)
        )
    else:
        parsed: set[Right] = set()
        known = ", ".join(r.value for r in DATA_RIGHTS)
        for text in raw_rights:
            right = _DATA_BY_VALUE.get(text)
            if right is None:
                raise click.ClickException(
                    f"[mcp.local] rights: {text!r} is not a data right; "
                    f"choose from {known}."
                )
            parsed.add(right)
        rights = frozenset(parsed)
    try:
        select = matchers_from(select_names, select_prefixes)
        exclude = matchers_from(exclude_names, exclude_prefixes)
    except ValueError as error:
        raise click.ClickException(f"[mcp.local]: {error}") from error
    try:
        refuse_blind_writes(rights, "the local role")
    except AccessError as error:
        raise click.ClickException(f"[mcp.local]: {error}") from error
    try:
        return AccessRole(
            name=LOCAL_ROLE.name,
            description=LOCAL_ROLE.description,
            mode=mode,
            collections=collections,
            select=select,
            exclude=exclude,
            rights=rights,
        )
    except AccessError as error:
        raise click.ClickException(
            f"[mcp.local]: {error} Use select_names or select_prefixes with "
            "collections = 'selected'."
        ) from error


@click.group("mcp", invoke_without_command=True)
@connection_options
@keys_options
@operational_options(OPERATIONAL, SERVER_SETTINGS)
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False),
    envvar=list(CONFIG_ENV),
    is_eager=True,
    expose_value=False,
    callback=lambda ctx, param, value: read_config(ctx, value, CONFIG_SPEC),
    help="A TOML file with the settings of the server, the same file format "
    "as `beanie admin`. A flag on the command line beats the file. The "
    "connection string is never read from it.",
)
@click.option(
    "--models",
    "model_modules",
    multiple=True,
    help="A module with your Beanie models, such as myapp.models. The server "
    "then knows the models: code queries use them, and links are opened. "
    "Repeatable. The current directory is searched.",
)
@click.option(
    "--run",
    "run_mode",
    type=click.Choice(RUN_WORDS),
    default="local",
    show_default=True,
    help="local: one person at their own machine (stdio, or HTTP on "
    "loopback), no login, nothing is kept. server: a shared deployment over "
    "HTTP, every client has a token tied to a user, users live in the "
    "database.",
)
@click.option(
    "--transport",
    type=click.Choice(["stdio", "http"]),
    default="stdio",
    show_default=True,
)
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option(
    "--port", type=click.IntRange(1, 65535), default=8765, show_default=True
)
@click.pass_context
def mcp_command(
    ctx: click.Context,
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    database: str | None,
    connect_timeout_ms: int,
    keys_file: str | None,
    keys_env: str | None,
    model_modules: tuple[str, ...],
    run_mode: str,
    transport: str,
    host: str,
    port: int,
) -> None:
    """Serve the database to MCP clients (AI assistants and tools).

    Without a subcommand this starts the server. `user`, `role` and `token`
    manage who may connect to a server in server mode; they act on the
    service collection of the database.
    """
    database = database or common.env_value(DB_ENV_NAMES)
    service_collection = str(
        config_value(ctx, "service_collection", SERVICE_COLLECTION)
    )
    ctx.obj = Connection(
        uri,
        uri_env,
        uri_file,
        database,
        connect_timeout_ms,
        service_collection,
        model_modules,
    )
    if ctx.invoked_subcommand is not None:
        return
    from beanie.platform.mcp._runtime import (
        McpConfig,
        open_session,
        resolve_run,
        serve_http,
        serve_http_server,
        serve_stdio,
    )

    # the server needs the extra: say so now, before the database is asked
    # (`beanie admin` imports what it needs at the same point)
    try:
        require("mcp")
    except ImportError as error:
        raise click.ClickException(missing_package_text(error)) from error
    connection = resolve_uri(uri, uri_env, uri_file)
    keys = resolve_keys(keys_file, keys_env)
    try:
        resolved = resolve_run(RunMode(run_mode), transport, host)
        config = McpConfig(
            **shared_settings(ctx),
            # the rights of a client are its token's, and the local run takes
            # its own from its role: the engine's ceiling is not a setting
            mode=Mode.FULL if resolved is RunMode.SERVER else Mode.READ_ONLY,
            run=resolved,
            local_role=local_role_from_config(ctx),
        )
    except ValidationError as error:
        raise click.ClickException(f"[mcp] {error}") from error
    except BeanieError as error:
        raise click.ClickException(with_hint(error)) from error
    proxy_headers = bool(
        config_value(ctx, "proxy_headers", DEFAULT_PROXY_HEADERS)
    )
    forwarded_allow_ips = config_value(ctx, "forwarded_allow_ips")
    trusted = check_network_start(
        host,
        proxy_headers=proxy_headers,
        forwarded_allow_ips=forwarded_allow_ips,
        allow_insecure=resolved is not RunMode.SERVER,
        insecure_message=(
            "tokens over plain HTTP can be read by anyone on the way; "
            "listen on 127.0.0.1, or put the server behind a reverse proxy "
            "that does TLS and pass --proxy-headers (or set proxy_headers = "
            "true in [server])"
        ),
    )
    models = require_models_or_stop(model_modules)

    async def run() -> None:
        await common.open_client(connection, connect_timeout_ms).close()
        async with (
            common.app_models(
                connection,
                database,
                models,
                timeout_ms=connect_timeout_ms,
                keys=keys,
            ),
            open_session(
                connection,
                database,
                config,
                timeout_ms=connect_timeout_ms,
                models=models,
            ) as session,
        ):
            if resolved is RunMode.SERVER:
                if not await session.accounts.users():
                    raise click.ClickException(
                        "there are no users yet; make a role with `beanie mcp "
                        "role create viewer --preset viewer`, a user with "
                        "`beanie mcp user create NAME --role viewer`, then a "
                        "token with `beanie mcp token create NAME --name "
                        "CLIENT`"
                    )
                await serve_http_server(
                    session,
                    config,
                    host,
                    port,
                    proxy_headers=proxy_headers,
                    forwarded_allow_ips=trusted,
                )
            elif transport == "stdio":
                await serve_stdio(session.local_toolbox(auth="stdio"))
            else:
                await serve_http(
                    session.local_toolbox(),
                    host,
                    port,
                    ping=session.ping,
                    allowed_hosts=config.hosts(),
                    proxy_headers=proxy_headers,
                    forwarded_allow_ips=trusted,
                )

    guarded(lambda: asyncio.run(run()))


mcp_command.add_command(role_group)
mcp_command.add_command(user_group)
mcp_command.add_command(token_group)
mcp_command.add_command(history_group)

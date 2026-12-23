"""`beanie admin`: the admin panel for a database, in a browser."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import click
from pydantic import TypeAdapter, ValidationError

if TYPE_CHECKING:
    from beanie.platform.admin import AdminConfig

from beanie._env_names import DB_ENV_NAMES, EnvName
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._net import is_loopback
from beanie._odm.utils.error_text import with_hint
from beanie._serving import http_config
from beanie._session_defaults import DEFAULT_ABSOLUTE, DEFAULT_IDLE
from beanie.exceptions import AdminSettingsError, BeanieError
from beanie.executors import _common as common
from beanie.executors._accounts import role_group, token_group, user_group
from beanie.executors._common import (
    DEFAULT_PROXY_HEADERS,
    MODE_WORDS,
    RUN_WORDS,
    Connection,
    check_network_start,
    connection_options,
    keys_options,
    missing_package_text,
    require_models_or_stop,
    resolve_keys,
    resolve_uri,
    with_accounts,
)
from beanie.executors._config import (
    CONFIG_ENV,
    OPERATIONAL,
    SERVER_SETTINGS,
    ConfigSpec,
    Setting,
    config_value,
    mcp_config_spec,
    operational_options,
    read_config,
    sections_of,
    shared_settings,
)
from beanie.executors._history import history_group
from beanie.notebook._limits import NotebookLimits, bounds
from beanie.platform.access._accounts import SERVICE_COLLECTION

# The top level keys of the file; every other setting is in a section.
CONFIG_KEYS: dict[str, tuple[str, type]] = {
    "run": ("run_mode", str),
    "mode": ("mode", str),
    "models": ("model_modules", list),
}


def _panel(
    name: str,
    kind: type,
    help: str,
    section: str = "admin",
    *,
    toml: str | None = None,
    choices: tuple[str, ...] = (),
) -> Setting:
    return Setting(name, kind, help, section, toml, choices)


# What only the panel has: a key in its section, a flag, nothing else. The
# connection string and the secret are left out on purpose (the secret is
# named by `secret_env`): a file in a repository is the wrong place for them.
PANEL_SETTINGS: tuple[Setting, ...] = (
    _panel(
        "title",
        str,
        "The title shown in the panel header and browser tab.",
    ),
    _panel(
        "session_idle_timeout",
        str,
        "How long an idle browser session lasts: an ISO 8601 duration.",
    ),
    _panel(
        "session_absolute_timeout",
        str,
        "The longest a browser session may last: an ISO 8601 duration.",
    ),
    _panel(
        "notebook",
        str,
        "The notebook mode.",
        choices=tuple(m.value for m in NotebookMode),
    ),
    _panel("notebook_runner", str, "The address of the notebook runner."),
    _panel(
        "notebook_runners",
        list,
        "The address of a notebook runner; repeatable.",
    ),
    _panel("notebook_gateway", str, "The address of the notebook gateway."),
    _panel(
        "notebook_runner_token_env",
        str,
        "The name of the environment variable that holds the runner token.",
    ),
    _panel(
        "notebook_gateway_token_env",
        str,
        "The name of the environment variable that holds the gateway token.",
    ),
    _panel(
        "notebook_timeout",
        float,
        "How many seconds one notebook cell may run.",
    ),
    _panel("notebook_folder", str, "The folder of the notebook files."),
    _panel(
        "store_sensitive_outputs",
        bool,
        "Keep the outputs of cells that read sensitive fields.",
    ),
    _panel(
        "output_retention_days",
        int,
        "How many days a stored notebook output is kept.",
    ),
    _panel("notebook_image", str, "The image of the container notebook."),
    _panel(
        "notebook_uri_env",
        str,
        "The name of the environment variable that holds the notebook "
        "connection string.",
    ),
    _panel("assistant", bool, "Turn the chat assistant on or off."),
    _panel(
        "assistant_auto_limit",
        int,
        "How many steps the assistant takes without asking.",
    ),
    _panel(
        "assistant_chat_ttl",
        str,
        "How long a chat of the assistant is kept: an ISO 8601 duration.",
    ),
    _panel("mcp_url", str, "The public address of the MCP server."),
    _panel(
        "analysis_max_rows",
        int,
        "The most rows the Analysis page reads.",
    ),
    _panel(
        "max_waiting", int, "The most people that can wait for one provider."
    ),
    _panel(
        "approval_days", int, "Days after which a waiting request is removed."
    ),
    _panel(
        "approval_rejected_days",
        int,
        "How many days a rejection blocks a new request.",
    ),
    _panel(
        "approval_default_role", str, "The role offered first on approval."
    ),
    _panel(
        "secret_env",
        str,
        "The name of the environment variable that holds the secret.",
    ),
    *(
        _panel(
            name, int, f"The notebook limit {name}.", "admin.notebook_limits"
        )
        for name in NotebookLimits.model_fields
    ),
    _panel(
        "tls_cert", str, "The certificate file of the TLS.", "tls", toml="cert"
    ),
    _panel("tls_key", str, "The key file of the TLS.", "tls", toml="key"),
    _panel(
        "insecure_cookies",
        bool,
        "Accept a login over plain HTTP on a trusted network.",
        "tls",
    ),
)
# the limits of the notebook, one key for each field of NotebookLimits.
LIMIT_NAMES = tuple(NotebookLimits.model_fields)
CONFIG_CHOICES = {
    "run_mode": RUN_WORDS,
    "mode": MODE_WORDS,
    "notebook": tuple(m.value for m in NotebookMode),
}
# the secret has its own message here; the shared ones are in _config
REFUSED_KEYS = {
    "secret": "the secret does not belong in a file; keep it in the "
    "environment variable named by secret_env in [admin]",
}
CONFIG_SPEC = ConfigSpec(
    CONFIG_KEYS,
    sections={
        **sections_of(OPERATIONAL, SERVER_SETTINGS, PANEL_SETTINGS),
    },
    choices=CONFIG_CHOICES,
    refused=REFUSED_KEYS,
    ignored=mcp_config_spec,
)

SECRET_ENV = EnvName.SECRET
NOTEBOOK_URI_ENV = EnvName.NOTEBOOK_URI
NOTEBOOK_RUNNER_TOKEN_ENV = EnvName.NOTEBOOK_RUNNER_TOKEN
NOTEBOOK_GATEWAY_TOKEN_ENV = EnvName.NOTEBOOK_GATEWAY_TOKEN


def _notebook_limits(
    ctx: click.Context,
    model: type[NotebookLimits],
    bounds: Callable[[str], tuple[int, int]],
) -> NotebookLimits:
    """The limits of the file, each checked against its bounds."""
    given = {
        name: config_value(ctx, name)
        for name in LIMIT_NAMES
        if config_value(ctx, name) is not None
    }
    try:
        return model(**given)
    except ValidationError as error:
        name = str(error.errors()[0]["loc"][0])
        low, high = bounds(name)
        value = given[name]
        kind = "" if isinstance(value, int) else "a whole number "
        raise click.ClickException(
            f"[admin.notebook_limits] {name} must be {kind}from {low} "
            f"to {high}, got {value}"
        ) from error


def _parse_duration(key: str, raw: object, example: str) -> dt.timedelta:
    """Parse an ISO 8601 duration from the config file or CLI via pydantic."""
    try:
        return TypeAdapter(dt.timedelta).validate_python(raw)
    except ValidationError as error:
        raise click.ClickException(
            f"[admin] {key} {raw!r} is not an ISO 8601 "
            f"duration such as {example}"
        ) from error


def _chat_ttl(raw: object) -> dict[str, Any]:
    """The time to live of a chat of the assistant from the config file, as
    the keyword of `AdminConfig`: nothing when the file says nothing (the
    default of the panel). An ISO 8601 duration such as `PT1H`: pydantic
    reads it, `AdminConfig` checks the limits."""
    if raw is None:
        return {}
    return {
        "assistant_chat_ttl": _parse_duration(
            "assistant_chat_ttl", raw, "PT1H or P2D"
        )
    }


def _session_settings(
    idle_raw: object, absolute_raw: object
) -> dict[str, Any]:
    """The session idle and absolute timeouts from the file or CLI, as the
    `session` keyword of `AdminConfig`: omitted when neither was given. A span
    that was not given is the default of the accounts of a server run (the
    only run that has sessions), and the pair is checked as it will be used,
    so a bad pair stops the start and never the first login."""
    if idle_raw is None and absolute_raw is None:
        return {}
    from beanie.platform.admin import SessionSettings

    idle = (
        DEFAULT_IDLE
        if idle_raw is None
        else _parse_duration("session_idle_timeout", idle_raw, "PT15M or PT2H")
    )
    absolute = (
        DEFAULT_ABSOLUTE
        if absolute_raw is None
        else _parse_duration(
            "session_absolute_timeout", absolute_raw, "PT4H or P1D"
        )
    )
    try:
        return {"session": SessionSettings(idle=idle, absolute=absolute)}
    except AdminSettingsError as problem:
        raise click.ClickException(
            f"[admin] session_idle_timeout ({idle}) cannot exceed "
            f"session_absolute_timeout ({absolute}; the default of a server "
            "run when it is not set). Lower --session-idle-timeout or raise "
            "--session-absolute-timeout."
        ) from problem


@dataclass(frozen=True, slots=True)
class AdminSettings:
    """The settings of the panel that the command line and the file give, with
    their defaults in one place. `from_context` reads them;
    `check` refuses what cannot work, in the order the messages always had."""

    title: str | None
    session_idle_timeout: Any
    session_absolute_timeout: Any
    assistant: Any
    notebook: NotebookMode | None
    notebook_timeout: float
    notebook_folder: Any
    store_sensitive_outputs: bool
    output_retention_days: Any
    notebook_image: Any
    notebook_uri: str | None
    notebook_runner: Any
    notebook_runners: Any
    notebook_gateway: Any
    notebook_runner_token: str | None
    notebook_gateway_token: str | None
    assistant_auto_limit: int
    assistant_chat_ttl: Any
    mcp_url: Any
    analysis_max_rows: int
    max_waiting: Any
    approval_days: Any
    approval_rejected_days: int
    approval_default_role: str
    secret_env: str
    tls_cert: Any
    tls_key: Any
    proxy_headers: bool
    forwarded_allow_ips: Any
    insecure_cookies: bool
    allowed_hosts: tuple[str, ...]

    @classmethod
    def from_context(cls, ctx: click.Context) -> AdminSettings:
        uri_variable = config_value(ctx, "notebook_uri_env")
        token_variable = config_value(ctx, "notebook_runner_token_env")
        gateway_variable = config_value(ctx, "notebook_gateway_token_env")
        named = config_value(ctx, "secret_env")
        raw_notebook = config_value(ctx, "notebook")
        return cls(
            title=config_value(ctx, "title"),
            session_idle_timeout=config_value(ctx, "session_idle_timeout"),
            session_absolute_timeout=config_value(
                ctx, "session_absolute_timeout"
            ),
            assistant=config_value(ctx, "assistant"),
            notebook=(
                NotebookMode(raw_notebook)
                if raw_notebook is not None
                else None
            ),
            notebook_timeout=float(
                config_value(ctx, "notebook_timeout", 600.0)
            ),
            notebook_folder=config_value(ctx, "notebook_folder"),
            store_sensitive_outputs=bool(
                config_value(ctx, "store_sensitive_outputs", False)
            ),
            output_retention_days=config_value(ctx, "output_retention_days"),
            notebook_image=config_value(ctx, "notebook_image"),
            notebook_uri=os.environ.get(str(uri_variable or NOTEBOOK_URI_ENV))
            or None,
            notebook_runner=config_value(ctx, "notebook_runner"),
            notebook_runners=config_value(ctx, "notebook_runners"),
            notebook_gateway=config_value(ctx, "notebook_gateway"),
            notebook_runner_token=os.environ.get(
                str(token_variable or NOTEBOOK_RUNNER_TOKEN_ENV)
            )
            or None,
            notebook_gateway_token=os.environ.get(
                str(gateway_variable or NOTEBOOK_GATEWAY_TOKEN_ENV)
            )
            or None,
            assistant_auto_limit=int(
                config_value(ctx, "assistant_auto_limit", 10)
            ),
            assistant_chat_ttl=config_value(ctx, "assistant_chat_ttl"),
            mcp_url=config_value(ctx, "mcp_url"),
            analysis_max_rows=int(
                config_value(ctx, "analysis_max_rows", 1000)
            ),
            max_waiting=config_value(ctx, "max_waiting"),
            approval_days=config_value(ctx, "approval_days"),
            approval_rejected_days=int(
                config_value(ctx, "approval_rejected_days", 30)
            ),
            approval_default_role=str(
                config_value(ctx, "approval_default_role", "viewer")
            ),
            secret_env=str(named) if named else SECRET_ENV,
            tls_cert=config_value(ctx, "tls_cert"),
            tls_key=config_value(ctx, "tls_key"),
            proxy_headers=bool(
                config_value(ctx, "proxy_headers", DEFAULT_PROXY_HEADERS)
            ),
            forwarded_allow_ips=config_value(ctx, "forwarded_allow_ips"),
            insecure_cookies=bool(
                config_value(ctx, "insecure_cookies", False)
            ),
            allowed_hosts=tuple(config_value(ctx, "allowed_hosts", ())),
        )

    def check(self, ctx: click.Context, *, server: bool, host: str) -> None:
        """Refuse a setting that cannot work (a message, exit 1)."""
        if not server and not is_loopback(host):
            raise click.ClickException(
                f"the local mode listens on loopback only, not on {host}; "
                "for a shared deployment use --run server"
            )
        if self.analysis_max_rows < 1:
            raise click.ClickException(
                "[admin] analysis_max_rows must be 1 or more; set "
                "--analysis-max-rows (or analysis_max_rows in [admin]) to at "
                "least 1."
            )
        for key, value in (
            ("max_waiting", self.max_waiting),
            ("approval_days", self.approval_days),
            ("output_retention_days", self.output_retention_days),
            ("approval_rejected_days", self.approval_rejected_days),
        ):
            if value is not None and int(value) < 1:
                flag = key.replace("_", "-")
                raise click.ClickException(
                    f"[admin] {key} must be 1 or more; set --{flag} "
                    f"(or {key} in [admin]) to at least 1."
                )
        if self.assistant_auto_limit < 1:
            raise click.ClickException(
                "[admin] assistant_auto_limit must be 1 or more; set "
                "--assistant-auto-limit (or assistant_auto_limit in [admin]) "
                "to at least 1."
            )
        if self.mcp_url is not None and not _web_address(self.mcp_url):
            raise click.ClickException(
                "[admin] mcp_url must be an address like "
                "https://mcp.example.com/mcp"
            )

    def secret_for(
        self, *, server: bool, host: str, connection: Connection
    ) -> tuple[str, bool, str | None]:
        """The secret of the server mode, whether cookies are secure, and the
        trusted proxies list; the server mode refuses a weak secret, an open
        login and no users."""
        secret = os.environ.get(self.secret_env, "")
        secure = True
        if server and len(secret) < 32:
            raise click.ClickException(
                f"the server mode needs a secret of at least 32 "
                f"characters in the environment variable "
                f"{self.secret_env}; make one with "
                '`python -c "import secrets; '
                'print(secrets.token_urlsafe(48))"`'
            )
        trusted = check_network_start(
            host,
            tls_cert=self.tls_cert,
            tls_key=self.tls_key,
            proxy_headers=self.proxy_headers,
            forwarded_allow_ips=self.forwarded_allow_ips,
            allow_insecure=self.insecure_cookies or not server,
            insecure_message=(
                "a login over plain HTTP can be read by anyone on the "
                "way; give a certificate and a key in [tls], or put the "
                "panel behind a proxy that does TLS (proxy_headers in "
                "[server]). To accept the risk on a trusted network, set "
                "insecure_cookies in [tls]"
            ),
        )
        if server:
            secure = not self.insecure_cookies
            found = with_accounts(
                connection, lambda accounts: accounts.users(), False
            )
            if not found:
                raise click.ClickException(
                    "there are no users yet; make an administrator with "
                    "`beanie admin user create NAME --role admin`"
                )
        return secret, secure, trusted

    def build_config(
        self,
        ctx: click.Context,
        *,
        key: str = "",
        mode: Mode = Mode.FULL,
        run: RunMode = RunMode.LOCAL,
        secret: str | None = None,
        secure_cookies: bool = True,
        connect_timeout_ms: int = 5_000,
        notebook_limits: NotebookLimits | None = None,
    ) -> AdminConfig:
        """Build `AdminConfig` from these parsed CLI/TOML settings."""
        from beanie.platform.admin import AdminConfig

        title_kw = {"title": self.title} if self.title is not None else {}
        session = _session_settings(
            self.session_idle_timeout, self.session_absolute_timeout
        )
        if session and run is RunMode.LOCAL:
            raise click.ClickException(
                "a local run has no sessions, so session_idle_timeout and "
                "session_absolute_timeout have no effect; use --run server"
            )
        return AdminConfig(
            key=key,
            mode=mode,
            run=run,
            secret=secret,
            secure_cookies=secure_cookies,
            **shared_settings(ctx),
            **title_kw,
            **session,
            connect_timeout_ms=connect_timeout_ms,
            notebook=self.notebook,
            notebook_runner=str(self.notebook_runner)
            if self.notebook_runner
            else None,
            notebook_runners=tuple(
                str(address) for address in self.notebook_runners or ()
            ),
            notebook_runner_token=self.notebook_runner_token,
            notebook_gateway_token=self.notebook_gateway_token,
            notebook_gateway=str(self.notebook_gateway)
            if self.notebook_gateway
            else "127.0.0.1:8401",
            notebook_timeout=self.notebook_timeout,
            notebook_folder=str(self.notebook_folder)
            if self.notebook_folder
            else None,
            store_sensitive_outputs=self.store_sensitive_outputs,
            output_retention_days=None
            if self.output_retention_days is None
            else int(self.output_retention_days),
            notebook_limits=notebook_limits or NotebookLimits(),
            notebook_image=self.notebook_image,
            notebook_uri=self.notebook_uri,
            assistant=self.assistant,
            assistant_auto_limit=self.assistant_auto_limit,
            **_chat_ttl(self.assistant_chat_ttl),
            mcp_url=self.mcp_url,
            analysis_max_rows=self.analysis_max_rows,
            max_waiting=None
            if self.max_waiting is None
            else int(self.max_waiting),
            approval_days=None
            if self.approval_days is None
            else int(self.approval_days),
            approval_rejected_days=self.approval_rejected_days,
            approval_default_role=self.approval_default_role,
        )


@click.group("admin", invoke_without_command=True)
@connection_options
@keys_options
@operational_options(OPERATIONAL, SERVER_SETTINGS, PANEL_SETTINGS)
@click.option(
    "--run",
    "run_mode",
    type=click.Choice(RUN_WORDS),
    default="local",
    show_default=True,
    help="local: one person at their own machine, started with a key, "
    "loopback only. server: a shared deployment with a login; people, roles "
    "and tokens live in the database.",
)
@click.option(
    "--mode",
    type=click.Choice(MODE_WORDS),
    default="full",
    show_default=True,
    help="The most the panel may do. What your database user may do lowers "
    "it further, and so does a role in server mode; use read-only to look "
    "without any risk.",
)
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option(
    "--port", type=click.IntRange(1, 65535), default=8080, show_default=True
)
@click.option(
    "--open",
    "open_browser",
    is_flag=True,
    help="Open the panel in your browser.",
)
@click.option(
    "--models",
    "model_modules",
    multiple=True,
    help="A module with your Beanie models, such as myapp.models. The panel "
    "then shows the fields and types the models declare and checks every "
    "change against them. Repeatable. The current directory is searched.",
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False),
    envvar=list(CONFIG_ENV),
    is_eager=True,
    expose_value=False,
    callback=lambda ctx, param, value: read_config(ctx, value, CONFIG_SPEC),
    help="A TOML file with the settings of the panel (for example "
    'notebook = "local"). A flag on the command line beats the file. The '
    "connection string and the secret are never read from it. This is the "
    "way to set up a shared deployment.",
)
@click.pass_context
def admin_command(
    ctx: click.Context,
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    database: str | None,
    connect_timeout_ms: int,
    keys_file: str | None,
    keys_env: str | None,
    run_mode: str,
    mode: str,
    host: str,
    port: int,
    open_browser: bool,
    model_modules: tuple[str, ...],
) -> None:
    """Open a database in your browser: look, query and, if you allow it, edit.

    Without a subcommand this starts the panel. The local mode is for one
    person at their own machine: the address printed at start carries a key,
    and only a browser that was given it can use the panel. The server mode
    is for a shared deployment: people log in, a role limits each of them, and
    `user`, `role` and `token` manage who may.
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
    connection = resolve_uri(uri, uri_env, uri_file)
    keys = resolve_keys(keys_file, keys_env)
    settings = AdminSettings.from_context(ctx)
    run = RunMode(run_mode)
    server = run is RunMode.SERVER
    settings.check(ctx, server=server, host=host)
    secret, secure, trusted = settings.secret_for(
        server=server, host=host, connection=ctx.obj
    )
    try:
        from beanie._announcing import AnnouncingServer
        from beanie.platform.admin import (
            create_admin_app,
            new_key,
        )
    except ImportError as error:
        raise click.ClickException(missing_package_text(error)) from error

    notebook_limits = _notebook_limits(ctx, NotebookLimits, bounds)
    key = "" if server else new_key()
    try:
        config = settings.build_config(
            ctx,
            key=key,
            mode=Mode(mode),
            run=run,
            secret=secret if server else None,
            secure_cookies=secure,
            connect_timeout_ms=connect_timeout_ms,
            notebook_limits=notebook_limits,
        )
        models = require_models_or_stop(model_modules)
        app = create_admin_app(
            config,
            uri=connection,
            database_name=database,
            models=models,
        )
    except ValidationError as error:
        raise click.ClickException(f"[admin] {error}") from error
    except BeanieError as error:
        raise click.ClickException(with_hint(error)) from error
    shown = f"[{host}]" if ":" in host else host
    scheme = "https" if settings.tls_cert else "http"
    address = f"{scheme}://{shown}:{port}/" + ("" if server else f"?key={key}")
    opener = webbrowser.open if open_browser else None
    runner = AnnouncingServer(
        http_config(
            app,
            host=host,
            port=port,
            log_level="warning",
            ssl_certfile=settings.tls_cert,
            ssl_keyfile=settings.tls_key,
            proxy_headers=settings.proxy_headers,
            forwarded_allow_ips=trusted,
        ),
        lambda: announce_start(address, server=server, opener=opener),
    )

    async def serve() -> None:
        async with common.app_models(
            connection,
            database,
            models,
            timeout_ms=config.connect_timeout_ms,
            keys=keys,
        ):
            await runner.serve()

    common.guarded(lambda: asyncio.run(serve()))


def announce_start(
    address: str,
    *,
    server: bool,
    opener: Callable[[str], object] | None,
) -> None:
    """Say where the panel is, once it listens; `opener` (the browser, for
    `--open`) is given the address too. A browser that cannot be opened does
    not stop the panel: the address is on the screen."""
    if server:
        click.echo(f"Beanie admin (server mode): {address}")
        click.echo("People log in with the users of the database.")
    else:
        click.echo(f"Beanie admin: {address}")
        click.echo("Stop with Ctrl+C. The address works only with this key.")
    if opener is not None:
        try:
            opener(address)
        except (OSError, webbrowser.Error) as error:
            click.echo(
                f"The browser was not opened ({error}); open the address "
                "above yourself.",
                err=True,
            )


def _web_address(text: str) -> bool:
    found = urlsplit(text)
    return found.scheme in ("http", "https") and bool(found.netloc)


admin_command.add_command(user_group)
admin_command.add_command(role_group)
admin_command.add_command(token_group)
admin_command.add_command(history_group)

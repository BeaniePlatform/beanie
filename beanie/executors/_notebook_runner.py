"""`beanie notebook-runner`: the service that runs notebooks in containers.

Run it as an ordinary user (a systemd user service is the model), next to a
rootless container engine: rootless Podman (`podman system service`) or
rootless Docker. The admin panel talks to it with a shared token; it never
needs the engine socket itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

import click

from beanie._env_names import EnvName
from beanie._net import is_loopback
from beanie._odm.utils.error_text import with_hint
from beanie._optional import require
from beanie.exceptions import (
    AdminSettingsError,
    ContainerError,
    MissingDependencyError,
)
from beanie.executors._common import (
    DEFAULT_PROXY_HEADERS,
    check_network_start,
    missing_package_text,
    read_secret_file,
)
from beanie.executors._config import (
    CONFIG_ENV,
    ConfigSpec,
    read_config,
)

CONFIG_KEYS: dict[str, tuple[str, type]] = {
    "socket": ("socket_path", str),
    "listen": ("listen", str),
    "token_file": ("token_file", str),
    "panel_token_file": ("panel_token_file", str),
    "allow_tag": ("allow_tag", bool),
    "allow_remote": ("allow_remote", bool),
    "panel_url": ("panel_url", str),
    "engine_socket": ("engine_socket", str),
    "runner_id": ("runner_id", str),
    "image": ("images", list),
    "runtime": ("runtime", str),
    "memory_mb": ("memory_mb", int),
    "cpus": ("cpus", float),
    "work_mb": ("work_mb", int),
    "pids": ("pids", int),
    "cell_seconds": ("cell_seconds", float),
    "idle_seconds": ("idle_seconds", float),
    "age_seconds": ("age_seconds", float),
    "per_person": ("per_person", int),
    "total": ("total", int),
}
CONFIG_SPEC = ConfigSpec(
    CONFIG_KEYS,
    choices={"runtime": ("runsc",)},
)
LEASE_SECONDS = 30.0  # the panel must vouch for a direct session this often
LOGIN_ENV = EnvName.NOTEBOOK_URI  # the connection string of the login
DEFAULT_PANEL = "http://127.0.0.1:8401"  # the gateway listener of the panel


def parse_images(images: tuple[str, ...]) -> dict[str, str]:
    """`name=reference` pairs; a bare reference is the image `default`."""
    found: dict[str, str] = {}
    for item in images:
        name, sep, reference = item.partition("=")
        if not sep:
            name, reference = "default", item
        if not name or not reference:
            raise click.ClickException(
                f"{item!r} is not an image: write name=reference"
            )
        found[name] = reference
    return found


class _PositiveFloat(click.ParamType):
    """A finite floating-point number strictly above zero."""

    name = "float"

    def convert(
        self,
        value: Any,
        param: click.Parameter | None,
        ctx: click.Context | None,
    ) -> float:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            self.fail(
                f"{value!r} is not a valid floating point value", param, ctx
            )
        if not math.isfinite(parsed) or parsed <= 0:
            self.fail(
                f"{value!r} must be a finite number above zero", param, ctx
            )
        return parsed


def _container_derive() -> Callable[[str, str], str]:
    """Lazy import of `_container.keys` so `--help` never loads the admin extra."""
    from beanie.notebook._container.keys import derive

    return derive


def _private_directory_problem(path: str) -> str | None:
    """Lazy import of `_container.paths` so `--help` never loads the admin extra."""
    from beanie.notebook._container.paths import (
        private_directory_problem,
    )

    return private_directory_problem(path)


def derive_label_key(token: str) -> str:
    """The key that hides the person in the labels of a container: made from
    the token, never the token itself."""
    derive = _container_derive()
    return derive(token, "labels")


def read_login_file(path: str) -> str:
    """The connection string of the notebook login from a file that only this
    user can read. It is read once; unlike an environment variable it is not
    in `/proc/<pid>/environ`, `systemctl show` or `docker inspect`."""
    text = read_secret_file(path, "login file")
    if not text:
        raise click.ClickException(f"the login file {path} is empty")
    return text


def harden_process(
    libc: Any = None, setrlimit: Callable[..., Any] | None = None
) -> bool:
    """Keep the memory of the runner (it holds the login) out of reach: no
    dump of it by another process of the same user (`PR_SET_DUMPABLE`), no
    core file (`RLIMIT_CORE`). Linux only. Gives True when the protection is
    on, False where this system has none (Windows, macOS: the caller says so).
    A protection that the system refuses is a `ClickException`, never silent."""
    if sys.platform == "win32":
        return False
    import resource

    if libc is None:
        import ctypes

        try:
            libc = ctypes.CDLL(None, use_errno=True)
        except OSError:
            libc = None
    limit = setrlimit or resource.setrlimit
    limit(resource.RLIMIT_CORE, (0, 0))
    if libc is None or not sys.platform.startswith("linux"):
        return False
    try:
        result = libc.prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE, not dumpable
    except Exception as error:
        raise click.ClickException(
            f"the runner could not make its memory undumpable "
            f"({type(error).__name__}: {error})"
        ) from error
    if result != 0:
        raise click.ClickException(
            "the runner could not make its memory undumpable "
            f"(prctl returned {result}); another process of this user could "
            "read the login of the runner. Run it where PR_SET_DUMPABLE is "
            "allowed."
        )
    return True


def derived_id(token: str) -> str:
    """A runner id from its token: runners with their own tokens have their
    own ids, so they never remove each other's containers."""
    derive = _container_derive()
    return "r-" + derive(token, "runner")[:12]


DEFAULT_LISTEN = "127.0.0.1:8400"


def parse_listen(text: str) -> tuple[str, int]:
    """`host:port` as (host, port): the one place that reads `--listen`. An IPv6
    address is written in brackets (`[::1]:8400`), an empty host is this
    machine."""
    try:
        parts = urlsplit("//" + text)
        host, port = parts.hostname, parts.port
    except ValueError:
        host = port = None
    if not port:
        raise click.ClickException(
            f"--listen {text!r} is not host:port (for example 127.0.0.1:8400 "
            "or [::1]:8400)"
        )
    return host or "127.0.0.1", port


def _check_panel_url(panel_url: str, *, allow_remote: bool) -> None:
    """Allow only unix:, https://host, or http://host (loopback unless
    `allow_remote`)."""
    parts = urlsplit(panel_url)
    if parts.scheme == "unix" and parts.path:
        return
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname:
        if not allow_remote and not is_loopback(parts.hostname):
            raise click.ClickException(
                f"the panel address {panel_url} is not on this machine and not "
                "https: use https, or give --allow-remote"
            )
        return
    raise click.ClickException(
        f"the panel address {panel_url!r} must use http, https, or unix "
        "(write http://host:port, https://host:port, or unix:/path)"
    )


def refuse_remote(
    listen: tuple[str, int] | None, panel_url: str, socket_path: str | None
) -> None:
    """The tokens are sent as they are: refuse an address that is not this
    machine unless the operator says so (F19 of the review)."""
    if not socket_path:
        host = (listen or parse_listen(DEFAULT_LISTEN))[0]
        check_network_start(
            host,
            allow_insecure=False,
            insecure_message=(
                f"--listen {host} is not on this machine, and the token "
                "would travel in clear text: listen on 127.0.0.1 or a unix "
                "socket, or give --allow-remote and put TLS in front"
            ),
        )
    _check_panel_url(panel_url, allow_remote=False)


def check_socket_directory(path: str) -> None:
    """The socket lives in a directory only this user can enter (F11)."""
    problem = _private_directory_problem(path)
    if problem is not None:
        raise click.ClickException(problem)


def read_token(path: str) -> str:
    """The shared token from its file. A file others can read is refused."""
    token = read_secret_file(path, "token file")
    if len(token) < 24:
        raise click.ClickException(
            "the token is too short: use at least 24 characters, for "
            'example `python -c "import secrets; print(secrets.token_urlsafe(32))"`'
        )
    return token


async def check(executor: Any, images: dict[str, str]) -> list[str]:
    """What is wrong with this setup, as plain sentences (none: all fine)."""
    problems: list[str] = []
    try:
        client = await asyncio.to_thread(executor._engine)
        await asyncio.to_thread(client.ping)
    except Exception as error:
        return [f"the container engine does not answer: {error}"]
    for name, reference in images.items():
        try:
            await asyncio.to_thread(client.images.get, reference)
        except Exception as error:
            from beanie.executors._notebook_image import (
                engine_said,
                is_missing_image,
            )

            if is_missing_image(error):
                problems.append(
                    f"the image {name!r} ({reference}) is not on this "
                    f"machine: pull it first (`podman pull {reference}`)"
                )
            else:
                problems.append(
                    f"the engine could not look for the image {name!r} "
                    f"({reference}): {engine_said(error)}"
                )
    return problems


def _direct(
    text: str, directory: str | None, max_sessions: int | None = None
) -> tuple[Any, Any]:
    """The login and the relay of a direct notebook, or an exit with the
    reason (the text never holds the password)."""
    from pathlib import Path

    from beanie.notebook._container.login import (
        parse_login,
        relay_target,
    )
    from beanie.notebook._container.relay import Relay

    if not directory:
        raise click.ClickException(
            "give --relay-directory: a private folder for the sockets of the "
            "sessions (the login reaches the database through them)"
        )
    problem = _private_directory_problem(os.path.join(directory, "relay.sock"))
    if problem is not None:
        raise click.ClickException(problem)
    try:
        login = parse_login(text)
        relay = Relay(
            relay_target(login),
            Path(directory),
            **({} if max_sessions is None else {"max_sessions": max_sessions}),
        )
    except ContainerError as error:
        raise click.ClickException(with_hint(error)) from None
    for note in login.notes:
        click.echo(note, err=True)
    return login, relay


def _read_named_logins(
    env_pairs: tuple[str, ...], file_pairs: tuple[str, ...]
) -> dict[str, str]:
    """The texts of the named logins, `NAME=VARIABLE` and `NAME=FILE`. Read
    once; a variable is removed from the environment. A name given twice is an
    exit with the reason."""
    from beanie.exceptions import AccessError
    from beanie.platform.access._role import check_notebook_login

    texts: dict[str, str] = {}

    def add(pair: str, option: str, read: Any) -> None:
        name, sep, source = pair.partition("=")
        if not sep or not source:
            raise click.ClickException(
                f"{option} takes NAME=SOURCE (a name, then the variable or "
                "the file that holds the connection string)"
            )
        try:
            check_notebook_login(name)
        except AccessError as error:
            # the text is not echoed: a connection string given by mistake
            # would show its password
            raise click.ClickException(
                f"{option}: the part before = is not a name for a login. "
                f"{error.beanie_hint}"
            ) from None
        if name in texts:
            raise click.ClickException(f"the login {name!r} is given twice")
        if "://" in source:
            # a connection string where a variable or a file belongs: it is
            # not echoed (its password would show)
            raise click.ClickException(
                f"{option}: after = give the name of a variable or the path "
                "of a file, not the connection string itself"
            )
        text = read(source)
        if not text:
            raise click.ClickException(
                f"the login {name!r} has no connection string in {source!r}"
            )
        texts[name] = text

    for pair in env_pairs:
        add(pair, "--named-login", lambda v: os.environ.pop(v, ""))
    for pair in file_pairs:
        add(pair, "--named-login-file", read_login_file)
    return texts


def _read_tokens(
    token_file: str,
    panel_token_file: str | None,
    *,
    check_only: bool,
    listen: str | None,
    socket_path: str | None,
    panel_url: str | None,
    allow_remote: bool,
) -> tuple[str, str]:
    """The two tokens (the panel's and the runner's) and, when the runner
    starts, the refusals that depend on where it listens."""
    token = read_token(token_file)
    panel_token = ""
    if not check_only:  # --check looks at the engine and the images only
        if not panel_token_file:
            raise click.ClickException(
                "give --panel-token-file: the token this runner uses to call "
                "the panel (not the same as --token-file)"
            )
        panel_token = read_token(panel_token_file)
        if panel_token == token:
            raise click.ClickException(
                "the two tokens must differ: one opens the runner to the "
                "panel, the other opens the panel to the runner"
            )
        address = None if socket_path or not listen else parse_listen(listen)
        if allow_remote:
            _check_panel_url(panel_url or DEFAULT_PANEL, allow_remote=True)
        else:
            refuse_remote(address, panel_url or DEFAULT_PANEL, socket_path)
        if socket_path:
            check_socket_directory(socket_path)
    return token, panel_token


def _read_login_text(login_env: str, login_file: str | None) -> str | None:
    """The login is read ONCE and removed from the environment: nothing the
    runner starts can find it there."""
    login_text = os.environ.pop(login_env, "") or None
    if login_file:
        if login_text is not None:
            raise click.ClickException(
                f"give one of --login-file and the variable {login_env}, "
                "not both"
            )
        login_text = read_login_file(login_file)
    return login_text


def _report_check(
    executor: Any,
    named: dict[str, str],
    own: Any,
    login_texts: list[str | None],
) -> None:
    """`--check`: say what is wrong with the engine, the images and the login
    (a message and exit 1), or that all is fine."""
    from beanie.notebook._container.login import check_login

    # the engine and the images are the ones of Docker: a foreign
    # executor is the business of the program that gives it
    problems = [] if own else asyncio.run(check(executor, named))
    for login_text in login_texts:
        if login_text is not None:
            try:
                problem = asyncio.run(check_login(login_text))
            except ContainerError as error:
                problem = with_hint(error)
            if problem is not None:
                problems.append(problem)
    if problems:
        for problem in problems:
            click.echo(f"problem: {problem}", err=True)
        raise click.ClickException(f"{len(problems)} problem(s) found")
    click.echo(
        "ok: the executor is the one given by the program"
        if own
        else "ok: the engine answers and the images are there"
    )


def _serve_config(
    app: Any, socket_path: str | None, listen: str | None
) -> Any:
    """Build the uvicorn Config for the notebook runner with the shared
    `DEFAULT_PROXY_HEADERS` default."""
    try:
        uvicorn = require("uvicorn")
    except MissingDependencyError as error:
        raise click.ClickException(str(error)) from error
    if socket_path:
        return uvicorn.Config(
            app,
            uds=socket_path,
            log_level="warning",
            proxy_headers=DEFAULT_PROXY_HEADERS,
        )
    host, port = parse_listen(listen or DEFAULT_LISTEN)
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        proxy_headers=DEFAULT_PROXY_HEADERS,
    )


def _serve(app: Any, socket_path: str | None, listen: str | None) -> None:
    """Run the app on the socket or the address."""
    config = _serve_config(app, socket_path, listen)
    uvicorn = require("uvicorn")
    if socket_path:
        click.echo(f"notebook runner on unix:{socket_path}")
    else:
        shown = f"[{config.host}]" if ":" in config.host else config.host
        click.echo(f"notebook runner on http://{shown}:{config.port}")
    uvicorn.Server(config).run()


@click.command(
    "notebook-runner",
    help="Run notebooks in containers for the admin panel.",
)
@click.option(
    "--config",
    "config_path",
    envvar=list(CONFIG_ENV),
    type=click.Path(dir_okay=False),
    is_eager=True,
    expose_value=False,
    callback=lambda ctx, param, value: read_config(ctx, value, CONFIG_SPEC),
    help="A config file (TOML) with these options. A flag beats the file.",
)
@click.option("--socket", "socket_path", help="Listen on this unix socket.")
@click.option("--listen", help="Listen on host:port (127.0.0.1:8400).")
@click.option(
    "--token-file",
    "token_file",
    help="File with the token the PANEL uses to call this runner.",
)
@click.option(
    "--panel-token-file",
    "panel_token_file",
    help="File with the token THIS RUNNER uses to call the panel (it must "
    "differ from the first one).",
)
@click.option("--panel-url", "panel_url", help="Address of the admin panel.")
@click.option("--engine-socket", "engine_socket", help="Docker API socket.")
@click.option(
    "--runner-id",
    "runner_id",
    help="Names the containers of this runner (default: made from the "
    "token, so two runners with their own tokens never touch each other).",
)
@click.option("--image", "images", multiple=True, help="name=reference.")
@click.option(
    "--allow-tag",
    "allow_tag",
    is_flag=True,
    help="Accept an image given by a tag (name:tag). By default an image "
    "must be pinned by digest (name@sha256:...).",
)
@click.option(
    "--allow-remote",
    "allow_remote",
    is_flag=True,
    help="Allow a listen address or a panel address that is not on this "
    "machine. The tokens then travel in clear text unless TLS is in front.",
)
@click.option(
    "--login-env",
    "login_env",
    default=LOGIN_ENV,
    show_default=True,
    help="The environment variable that holds the connection string of the "
    "notebook login (a database user that can only read). With it, sessions "
    "reach the database through the relay, never directly.",
)
@click.option(
    "--login-file",
    "login_file",
    help="A file (mode 600) that holds the connection string of the notebook "
    "login. Better than the variable: it is not shown by `docker inspect`, "
    "`systemctl show` or /proc. Use one of the two, not both.",
)
@click.option(
    "--named-login",
    "named_logins",
    multiple=True,
    help="NAME=VARIABLE: one more login (a variable that holds its "
    "connection string), chosen by the role of a person that names it. "
    "Repeat for several. Names as in `beanie notebook login-plan`.",
)
@click.option(
    "--named-login-file",
    "named_login_files",
    multiple=True,
    help="NAME=FILE: one more login, from a file (mode 600).",
)
@click.option(
    "--relay-directory",
    "relay_directory",
    help="A private folder for the relay sockets of the sessions (needed "
    "with a login).",
)
@click.option("--runtime", type=click.Choice(["runsc"]))
@click.option("--memory-mb", "memory_mb", type=click.IntRange(min=1))
@click.option("--cpus", type=_PositiveFloat())
@click.option("--work-mb", "work_mb", type=click.IntRange(min=1))
@click.option("--pids", type=click.IntRange(min=1))
@click.option("--cell-seconds", "cell_seconds", type=_PositiveFloat())
@click.option("--idle-seconds", "idle_seconds", type=_PositiveFloat())
@click.option("--age-seconds", "age_seconds", type=_PositiveFloat())
@click.option("--per-person", "per_person", type=click.IntRange(min=1))
@click.option("--total", type=click.IntRange(min=1))
@click.option("--check", "check_only", is_flag=True, help="Check and exit.")
@click.pass_obj
def notebook_runner_command(
    given: Any,
    socket_path: str | None,
    listen: str | None,
    token_file: str | None,
    panel_url: str | None,
    panel_token_file: str | None,
    engine_socket: str | None,
    runner_id: str | None,
    images: tuple[str, ...],
    allow_tag: bool,
    allow_remote: bool,
    login_env: str,
    login_file: str | None,
    named_logins: tuple[str, ...],
    named_login_files: tuple[str, ...],
    relay_directory: str | None,
    runtime: str | None,
    memory_mb: int | None,
    cpus: float | None,
    work_mb: int | None,
    pids: int | None,
    cell_seconds: float | None,
    idle_seconds: float | None,
    age_seconds: float | None,
    per_person: int | None,
    total: int | None,
    check_only: bool,
) -> None:
    if not token_file:
        raise click.ClickException(
            "give --token-file: the token the panel and the runner share"
        )
    token, panel_token = _read_tokens(
        token_file,
        panel_token_file,
        check_only=check_only,
        listen=listen,
        socket_path=socket_path,
        panel_url=panel_url,
        allow_remote=allow_remote,
    )
    named = parse_images(images)
    if not named:
        raise click.ClickException(
            "give at least one --image (name=reference, or a bare "
            "reference for the image `default`)"
        )
    try:
        from beanie.notebook._container.engine import DockerExecutor
        from beanie.notebook._container.http import HttpPanel, build_app
        from beanie.notebook._container.limits import DEFAULTS, Limits
        from beanie.notebook._container.login import check_login
        from beanie.notebook._container.runner import NamedLogin, Runner
        from beanie.notebook._container.sessions import (
            NOTEBOOK_LABEL,
            RunnerConfig,
        )
    except ImportError as error:
        raise click.ClickException(missing_package_text(error)) from error

    login_text = _read_login_text(login_env, login_file)
    named_texts = _read_named_logins(named_logins, named_login_files)
    if not harden_process():
        click.echo(
            "warning: this system cannot keep the memory of the runner out "
            "of reach of other processes of the same user (Linux only)",
            err=True,
        )
    login = relay = None
    held: dict[str, Any] = {}
    relay_sessions = DEFAULTS.total if total is None else total
    for name, text in named_texts.items():
        parsed, named_relay = _direct(text, relay_directory, relay_sessions)
        held[name] = NamedLogin(text, parsed, named_relay)
    if login_text is not None:
        # the relay holds a share of its connections for every session the
        # runner may have (its containers), so a late one is not left with none
        login, relay = _direct(login_text, relay_directory, relay_sessions)
    from beanie.notebook._container.executor import Executor

    own = given if isinstance(given, Executor) else None
    executor: Any = own or DockerExecutor(
        engine_socket, relay_directory=relay_directory
    )
    if check_only:
        _report_check(
            executor, named, own, [login_text, *named_texts.values()]
        )
        return
    try:
        limits = Limits(
            memory_mb=memory_mb,
            cpus=cpus,
            work_mb=work_mb,
            pids=pids,
            cell_seconds=cell_seconds,
            idle_seconds=idle_seconds,
            age_seconds=age_seconds,
            per_person=per_person,
            total=total,
        )
        config = RunnerConfig(
            runner_id=runner_id or derived_id(token),
            images=named,
            defaults=limits,
            caps=limits,
            require_digest=not allow_tag,
            runtime=runtime,
            label_key=derive_label_key(token),
            relay_directory=relay_directory if (login or held) else None,
            login=login,
            lease_seconds=LEASE_SECONDS if (login or held) else None,
        )
        panel = HttpPanel(panel_url or DEFAULT_PANEL, panel_token)
        for each in [login_text, *named_texts.values()]:
            if each is not None:
                problem = asyncio.run(check_login(each))
                if problem is not None:
                    raise click.ClickException(problem)
        runner = Runner(
            executor,
            config,
            panel,
            relay=relay,
            login_uri=login_text,
            logins=held,
        )
    except ContainerError as error:
        raise click.ClickException(with_hint(error)) from None

    @contextlib.asynccontextmanager
    async def lifespan(_app: Any) -> AsyncIterator[None]:
        await _warn_foreign_containers(
            executor, config.runner_id, NOTEBOOK_LABEL
        )
        runner.start_maintaining()
        try:
            yield
        finally:
            await runner.close()
            await panel.aclose()

    app = build_app(runner, token, lifespan=lifespan)
    _serve(app, socket_path, listen)


async def _warn_foreign_containers(
    executor: Any, own_id: str, label: tuple[str, str]
) -> None:
    """Warn at startup if the engine holds notebook containers belonging to
    another runner id (for example after rotating the runner token)."""
    try:
        containers = await executor.list_labeled(*label)
    except Exception as error:
        logging.getLogger(__name__).warning(
            "could not check for orphan notebook containers: %s", error
        )
        return
    foreign = sorted(
        {
            info.labels.get("beanie.runner") or "(unknown)"
            for info in containers
            if info.labels.get("beanie.runner") != own_id
        }
    )
    if foreign:
        click.echo(
            "warning: found notebook containers owned by another runner id "
            f"({', '.join(foreign)}); if you rotated the token, pass "
            "--runner-id to keep cleaning them up",
            err=True,
        )


def serve_notebook_runner(
    executor: Any = None, argv: Sequence[str] = ()
) -> None:
    """
    Start the notebook runner like `beanie notebook-runner ARGS`, with
    `executor` (a subclass of `beanie.platform.admin.Executor`) in place of Docker.
    Without one the Docker (or Podman) engine is used.
    """
    from beanie.notebook._container.executor import Executor

    if executor is not None and not isinstance(executor, Executor):
        raise AdminSettingsError(
            f"the executor must be an instance of beanie.platform.admin.Executor, "
            f"not {type(executor).__name__}",
            hint="Subclass beanie.platform.admin.Executor and pass an instance of it, or pass nothing to use Docker.",
        )
    notebook_runner_command.main(
        args=list(argv),
        prog_name="notebook-runner",
        standalone_mode=False,
        obj=executor,
    )

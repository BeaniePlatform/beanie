"""
What the command line modules share: the connection options, finding the
connection string, running a command so that expected failures become clean
messages, and reaching the accounts. Command modules import from here, never
from each other.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import click
from pydantic import TypeAdapter, ValidationError
from pymongo import AsyncMongoClient
from pymongo.errors import InvalidURI, OperationFailure, PyMongoError

from beanie._b64 import b64url_decode
from beanie._deprecation import warn_deprecated
from beanie._env_names import URI_ENV_NAMES, EnvName
from beanie._modes import Mode, RunMode
from beanie._net import is_loopback
from beanie._odm.utils.error_text import with_hint
from beanie._optional import OPTIONAL, not_installed
from beanie._rights_patterns import Name, Prefix
from beanie.documents import Document
from beanie.exceptions import (
    BeanieError,
    IntrospectionError,
    NoKeysError,
)
from beanie.exceptions._core import NO_KEYS_HINT
from beanie.platform.access._accounts import Accounts, ServiceCollectionName
from beanie.platform.introspection._inspector import scrub
from beanie.platform.introspection._models import load_models

if TYPE_CHECKING:
    from beanie._odm.fields.encrypted import Keys

DEFAULT_PROXY_HEADERS = False
LOOPBACK_PROXY = "127.0.0.1"

F = TypeVar("F", bound=Callable[..., Any])
_T = TypeVar("_T")


def names_callback(
    _context: click.Context, _option: click.Parameter, texts: tuple[str, ...]
) -> tuple[Name, ...]:
    """Click callback converting repeatable collection names into `Name`."""
    try:
        return tuple(Name(text) for text in texts)
    except ValueError as error:
        raise click.BadParameter("a collection name is not empty") from error


def prefixes_callback(
    _context: click.Context, _option: click.Parameter, texts: tuple[str, ...]
) -> tuple[Prefix, ...]:
    """Click callback converting repeatable prefixes into `Prefix`."""
    try:
        return tuple(Prefix(text) for text in texts)
    except ValueError as error:
        raise click.BadParameter("a prefix is not empty") from error


def _first_set(names: Sequence[str]) -> tuple[str, str] | None:
    """The name and the value of the first of `names` that is set in the
    environment to a text that is not empty."""
    for name in names:
        value = os.environ.get(name)
        if value:
            return name, value
    return None


def env_name(names: Sequence[str]) -> str | None:
    """The name of the first variable of `names` that is set (an empty one
    counts as not set)."""
    found = _first_set(names)
    return None if found is None else found[0]


def env_value(names: Sequence[str]) -> str | None:
    """The value of the first variable of `names` that is set, or None."""
    found = _first_set(names)
    return None if found is None else found[1]


def connection_options(function: F) -> F:
    options = [
        click.option(
            "--connection-string",
            "uri",
            default=None,
            help="Connection string. Visible in process lists, so prefer "
            "--connection-string-env or --connection-string-file.",
        ),
        click.option(
            "--connection-string-env",
            "uri_env",
            default=None,
            help="Name of the environment variable holding the connection "
            "string. Defaults to BEANIE_URI and its aliases.",
        ),
        click.option(
            "--connection-string-file",
            "uri_file",
            type=click.Path(exists=True, dir_okay=False),
            default=None,
            help="File whose content is the connection string.",
        ),
        click.option(
            "--database",
            default=None,
            help="Database name. Defaults to BEANIE_DB or the one in the URI.",
        ),
        click.option(
            "--connect-timeout-ms",
            type=click.IntRange(min=1),
            default=10_000,
            show_default=True,
            help="How long to wait for the server.",
        ),
    ]
    for option in reversed(options):
        function = option(function)
    return function


def one_spelling(
    main: str, value: Any, aliases: Sequence[tuple[str, Any]]
) -> Any:
    """The value of an option that has released spellings of 2.2.0 as
    aliases. `aliases` are the spelling and the
    value each alias got (None when it was not given). An alias that is given
    warns with the replacement. A main name and an alias given together, or
    two aliases, are a usage error that names both, so no value is dropped
    without a word."""
    given = [(spelling, got) for spelling, got in aliases if got is not None]
    if value is not None and given:
        raise click.UsageError(
            f"{main} and {given[0][0]} are the same option: give only {main}"
        )
    if len(given) > 1:
        raise click.UsageError(
            f"{given[0][0]} and {given[1][0]} are the same option: "
            f"give only {main}"
        )
    if not given:
        return value
    spelling, got = given[0]
    warn_deprecated(spelling, main)
    return got


def read_text_file(path: str | os.PathLike[str], what: str) -> str:
    """The text of a file the user named, or a message of the command: a
    folder, a missing or locked file and a file that is not UTF-8 text are not
    a traceback."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise click.ClickException(
            f"cannot read {what} {path}: it is not UTF-8 text"
        ) from None
    except OSError as error:
        raise click.ClickException(
            f"cannot read {what} {path}: {error.strerror or error}"
        ) from error


def is_secret_mode_allowed(
    mode: int, *, read_only_fs: bool, owned_by_self: bool
) -> bool:
    """Whether a secret file permission mode is safe to read: strict owner-only
    on local writable filesystems, allowing read-only non-writable secret mounts
    (such as Docker Compose secrets) while always refusing group/world-writable
    or executable modes."""
    if not (mode & (stat.S_IRWXG | stat.S_IRWXO)):
        return True
    if mode & (stat.S_IWGRP | stat.S_IWOTH | stat.S_IXGRP | stat.S_IXOTH):
        return False
    if read_only_fs:
        return True
    return not owned_by_self and not (mode & stat.S_IWUSR)


def read_secret_file(path: str, what: str) -> str:
    """The text of a file that only this user can read (`what` is "login
    file" or "token file" in the messages), stripped. A file others can read
    is refused on local writable filesystems; read-only container secret mounts
    with zero group/other write bits are allowed. One definition for every file
    that holds a secret: the login file, the token file, the connection string
    file, and the encryption keys file."""
    try:
        info = os.stat(path)
        with open(path, encoding="utf-8") as handle:
            text = handle.read().strip()
    except (OSError, UnicodeDecodeError) as error:
        raise click.ClickException(
            f"cannot read the {what} {path}: "
            f"{getattr(error, 'strerror', None) or 'not UTF-8 text'}"
        ) from None
    if sys.platform != "win32":
        read_only_fs = bool(os.statvfs(path).f_flag & os.ST_RDONLY)
        owned_by_self = info.st_uid == os.geteuid()
        if not is_secret_mode_allowed(
            stat.S_IMODE(info.st_mode),
            read_only_fs=read_only_fs,
            owned_by_self=owned_by_self,
        ):
            if owned_by_self and not read_only_fs:
                raise click.ClickException(
                    f"the {what} {path} can be read by other users: "
                    f"`chmod 600 {path}`"
                )
            raise click.ClickException(
                f"the {what} {path} has unsafe permissions for a secret "
                "owned by another user; mount it read-only (mode 0440/0444) "
                "or make it readable only by its owner"
            )
    return text


def check_network_start(
    host: str,
    *,
    tls_cert: str | None = None,
    tls_key: str | None = None,
    proxy_headers: bool = DEFAULT_PROXY_HEADERS,
    forwarded_allow_ips: str | None = None,
    allow_insecure: bool = False,
    insecure_message: str,
) -> str | None:
    """Shared network/TLS start check for `beanie admin`, `beanie mcp`, and
    `beanie notebook-runner`. Returns the trusted proxy list for uvicorn
    (`None` when `proxy_headers` is off)."""
    if bool(tls_cert) != bool(tls_key):
        raise click.ClickException(
            "[tls] cert and key go together; pass both --tls-cert and "
            "--tls-key (or set both cert and key in [tls])."
        )
    if forwarded_allow_ips and not proxy_headers:
        raise click.ClickException(
            "[server] forwarded_allow_ips only works together with "
            "proxy_headers; pass --proxy-headers (or set "
            "proxy_headers = true in [server])."
        )
    trusted = (
        (forwarded_allow_ips or LOOPBACK_PROXY) if proxy_headers else None
    )
    if trusted is not None and "*" in trusted:
        click.echo(
            "warning: '*' believes the X-Forwarded-* headers of every "
            "client that can reach the port, so the address and the "
            "scheme in the logs can be faked; list the addresses of your "
            "proxy instead.",
            err=True,
        )
    protected = bool(tls_cert) or proxy_headers or is_loopback(host)
    if not protected and not allow_insecure:
        raise click.ClickException(insecure_message)
    return trusted


def keys_options(function: F) -> F:
    """Add `--keys-file` and `--keys-env` to commands that initialize models."""
    options = [
        click.option(
            "--keys-file",
            "keys_file",
            type=click.Path(exists=True, dir_okay=False),
            default=None,
            help="File holding the base64-encoded encryption root key "
            "(at least 32 bytes). Never put encryption keys in a config file.",
        ),
        click.option(
            "--keys-env",
            "keys_env",
            default=None,
            help="Name of the environment variable holding the base64-encoded "
            "encryption root key. Defaults to BEANIE_KEYS when set.",
        ),
    ]
    for option in reversed(options):
        function = option(function)
    return function


def _decode_root_key(
    text: str,
    source: str,
    error: type[click.ClickException],
) -> Keys:
    from beanie._odm.fields.encrypted import Keys
    from beanie._odm.fields.sensitive_value import Sensitive

    example = (
        '`python -c "import base64, secrets; '
        'print(base64.b64encode(secrets.token_bytes(32)).decode())"`'
    )
    try:
        if "+" in text or "/" in text:
            raw = base64.b64decode(text, validate=True)
        else:
            stripped = text.rstrip("=")
            if len(text) != len(stripped) and len(text) % 4 != 0:
                raise ValueError("invalid base64 padding")
            raw = b64url_decode(stripped)
    except (binascii.Error, ValueError):
        raise error(
            f"invalid base64 encryption root key in {source}: encode at "
            f"least 32 random bytes with base64, for example {example}"
        ) from None
    try:
        return Keys(root=Sensitive(raw))
    except ValidationError:
        raise error(
            f"encryption root key in {source} is too short (need at least "
            f"32 bytes): make one with {example}"
        ) from None


def resolve_keys(
    keys_file: str | None,
    keys_env: str | None,
    error: type[click.ClickException] = click.ClickException,
) -> Keys | None:
    """Load `Keys(root=...)` from `--keys-file`, `--keys-env`, or `BEANIE_KEYS`.
    Returns None when no source is set. Never reads from TOML config files."""
    if keys_file is not None and keys_env is not None:
        raise click.UsageError(
            "conflicting encryption keys options: --keys-file, --keys-env. "
            "Pass only one of --keys-file or --keys-env."
        )
    if keys_file is not None:
        try:
            text = read_secret_file(keys_file, "keys file")
        except click.ClickException as problem:
            raise error(problem.message) from None
        if not text:
            raise error(f"the keys file {keys_file} is empty")
        return _decode_root_key(text, keys_file, error)
    if keys_env is not None:
        value = (env_value((keys_env,)) or "").strip()
        if not value:
            raise error(f"environment variable {keys_env} is not set")
        return _decode_root_key(value, keys_env, error)
    value = (env_value((EnvName.KEYS,)) or "").strip()
    if not value:
        return None
    return _decode_root_key(value, EnvName.KEYS, error)


def write_text_file(
    path: str | os.PathLike[str], text: str, what: str
) -> None:
    """Write a file the user named whole or not at all (a temporary file next
    to it, then `os.replace`; the old mode is kept), or say why not as a
    message of the command (no folder, no right to write, a folder in its
    place)."""
    target = Path(path)
    temporary = None
    try:
        try:
            mode = stat.S_IMODE(target.stat().st_mode)
        except FileNotFoundError:
            mode = None
        descriptor, temporary = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}."
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        if mode is None:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.chmod(temporary, mode)
        os.replace(temporary, target)
        temporary = None
    except OSError as error:
        raise click.ClickException(
            f"cannot write {what} {path}: {error.strerror or error}"
        ) from error
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                os.unlink(temporary)


def make_folder(path: str | os.PathLike[str], what: str) -> None:
    """Make a folder (and its parents) the user named, or say why not as a
    message of the command (a file stands in the way, no right to write)."""
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise click.ClickException(
            f"cannot make {what} {path}: {error.strerror or error}"
        ) from error


def copy_file(
    source: str | os.PathLike[str],
    target: str | os.PathLike[str],
    what: str,
) -> None:
    """Copy a file into a place the user named, or say why not."""
    try:
        with open(source, "rb") as origin, open(target, "xb") as copy:
            shutil.copyfileobj(origin, copy)
    except FileExistsError as error:
        raise click.ClickException(
            f"{what} {target} exists already, it was not touched"
        ) from error
    except OSError as error:
        raise click.ClickException(
            f"cannot write {what} {target}: {error.strerror or error}"
        ) from error


# the words of the modes, for the options that take one
MODE_WORDS = tuple(mode.value for mode in Mode)
# the runs a command line starts: the embedded run lives in the host's code
RUN_WORDS = tuple(run.value for run in RunMode if run is not RunMode.EMBEDDED)


def uri_from_flags(
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    error: type[click.ClickException] = click.ClickException,
) -> str | None:
    """The connection string given on the command line: `--connection-string`,
    `--connection-string-file`, or the variable named by
    `--connection-string-env`. Passing more than one raises `click.UsageError`.
    None when none of them is given. One definition for `beanie migrations`
    and every other command; `error` is the exception for a file or a variable
    that gives nothing."""
    given = [
        flag
        for flag, value in (
            ("--connection-string", uri),
            ("--connection-string-file", uri_file),
            ("--connection-string-env", uri_env),
        )
        if value is not None
    ]
    if len(given) > 1:
        flags = ", ".join(given)
        raise click.UsageError(
            f"conflicting connection string options: {flags}. "
            "Pass only one of --connection-string, --connection-string-file, "
            "or --connection-string-env."
        )
    if uri is not None:
        return uri
    if uri_file is not None:
        try:
            text = read_secret_file(uri_file, "connection string file")
        except click.ClickException as problem:
            raise error(problem.message) from None
        if text:
            return text
        raise error(f"{uri_file} is empty")
    if uri_env:
        value = env_value((uri_env,))
        if value:
            return value
        raise error(f"environment variable {uri_env} is not set")
    return None


def resolve_uri(
    uri: str | None, uri_env: str | None, uri_file: str | None
) -> str:
    value = uri_from_flags(uri, uri_env, uri_file)
    if value:
        return value
    value = env_value(URI_ENV_NAMES)
    if value:
        return value
    raise click.ClickException(
        "no connection string: use --connection-string-env, "
        "--connection-string-file or set BEANIE_URI"
    )


@dataclass(frozen=True, slots=True)
class Connection:
    """What the subcommands need to reach the service collection."""

    uri: str | None
    uri_env: str | None
    uri_file: str | None
    database: str | None
    timeout_ms: int
    collection: str
    model_modules: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # the same rule as the field of AdminConfig and McpConfig, so the
        # commands never write a collection under a name the panel and the
        # server refuse; pydantic's own message, as a clean command error
        try:
            TypeAdapter(ServiceCollectionName).validate_python(self.collection)
        except ValidationError as error:
            raise click.ClickException(
                "; ".join(
                    f"service_collection: {found['msg']}"
                    for found in error.errors()
                )
                + f" (the value is {self.collection!r}; set service_collection"
                " in [policy] of the config file or with"
                " --service-collection)"
            ) from error


def load_models_or_stop(modules: tuple[str, ...]) -> list[type[Document]]:
    """The models of the given modules, or a clear message. One definition
    for the admin panel and the MCP server."""
    if not modules:
        return []
    try:
        found = load_models(modules)
    except IntrospectionError as error:
        raise click.ClickException(str(error)) from error
    documents = [model for model in found if issubclass(model, Document)]
    if not documents:
        raise click.ClickException(
            "no Beanie documents were found in: " + ", ".join(modules)
        )
    return documents


def require_models_or_stop(modules: tuple[str, ...]) -> list[type[Document]]:
    """The models of `beanie admin` and `beanie mcp`: both need `--models`,
    because a collection without a model is not shown. Without it the start
    stops and says how to make the models."""
    if not modules:
        raise click.ClickException(
            "no models were given: `beanie admin` and `beanie mcp` show only "
            "the collections that have a model. Make the models once with "
            "`beanie generate models --all --out models/shop.py` (or "
            "`beanie generate app --all --out ./shop_app`), review the "
            "file, then start with `--models models.shop`"
        )
    return load_models_or_stop(modules)


def missing_package_text(error: ImportError) -> str:
    """What an ImportError means for the person: the extra that brings the
    missing package, or the error itself when it is not one of ours (a models
    module of the application that does not import)."""
    name = (error.name or "").split(".")[0]
    extra = OPTIONAL.get(name)
    if extra is not None:
        return not_installed(name, extra).message
    return str(error)


def guarded(action: Callable[[], _T]) -> _T | None:
    """Run a command, turning the expected failures into clean messages."""
    try:
        return action()
    except OperationFailure as error:
        if error.code == 13:
            raise click.ClickException(
                "the database user may not do this; the service collection "
                "needs the right to read and write"
            ) from error
        raise click.ClickException(scrub(str(error))) from error
    except PyMongoError as error:
        raise click.ClickException(scrub(str(error))) from error
    except BeanieError as error:
        raise click.ClickException(scrub(with_hint(error))) from error
    except ImportError as error:
        raise click.ClickException(missing_package_text(error)) from error
    except KeyboardInterrupt:
        return None  # Ctrl+C ends the command quietly (a decision, tested)


_BAD_URI_MESSAGE = (
    "the connection string cannot be read; if the username or password "
    "contains special characters, encode them with urllib.parse.quote_plus"
)


def open_client(
    uri: str, timeout_ms: int | None = None
) -> AsyncMongoClient[Any]:
    """Create an `AsyncMongoClient`, turning any URI parsing failure into a
    fixed message without PyMongo's error text (which can quote password
    fragments)."""
    options: dict[str, Any] = {}
    if timeout_ms is not None:
        options["serverSelectionTimeoutMS"] = timeout_ms
    try:
        return AsyncMongoClient(uri, **options)
    except (InvalidURI, ValueError) as error:
        raise click.ClickException(_BAD_URI_MESSAGE) from error


def with_accounts(
    connection: Connection,
    action: Callable[[Accounts], Awaitable[_T]],
    write: bool = True,
) -> _T | None:
    """Run `action` on the accounts of the service collection. The command
    starts them; a command that only lists passes
    `write=False`, so it makes no collection and no index."""
    from beanie.platform.access._connect import pick_database

    uri = resolve_uri(connection.uri, connection.uri_env, connection.uri_file)

    async def run() -> _T:
        client = open_client(uri, connection.timeout_ms)
        try:
            target = pick_database(client, connection.database)
            accounts = Accounts(target, connection.collection)
            await accounts._start(indexes=write)  # the command starts its own
            return await action(accounts)
        finally:
            await client.close()

    return guarded(lambda: asyncio.run(run()))


_CLI_KEYS_FORMS = (
    " On the command line, pass --keys-file PATH or --keys-env NAME, or set "
    "BEANIE_KEYS."
)


@contextlib.contextmanager
def keys_hint() -> Iterator[None]:
    """Run the block that calls `init_beanie` for a command that has the keys
    options; a `NoKeysError` leaves it with the forms of the command line
    added to its hint (the library hint names only `keys=Keys(...)`)."""
    try:
        yield
    except NoKeysError as error:
        hint = NO_KEYS_HINT + _CLI_KEYS_FORMS
        raise NoKeysError(error.message, hint=hint) from error


@contextlib.asynccontextmanager
async def app_models(
    uri: str,
    database: str | None,
    models: Sequence[type[Document]],
    timeout_ms: int | None = None,
    *,
    keys: Keys | None = None,
) -> AsyncIterator[None]:
    """Set the models up for a command that serves them (`beanie admin`,
    `beanie mcp`): the library never calls `init_beanie`, the
    command does, in its main. No index work: looking must not change the
    database. With no models it does nothing. The client is closed at the
    end of the block, so the command serves inside it."""
    if not models:
        yield
        return
    from beanie import init_beanie
    from beanie.platform.access._connect import pick_database

    client = open_client(uri, timeout_ms)
    try:
        with keys_hint():
            await init_beanie(
                database=pick_database(client, database),
                document_models=list(models),
                skip_indexes=True,
                skip_search_indexes=True,
                keys=keys,
            )
        yield
    finally:
        await client.close()

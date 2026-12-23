"""
The config file of the command line commands (`beanie admin`, `beanie mcp`).

One loader for both, so the file reads the same everywhere: TOML, a key for
the option it stands for, a flag on the command line beats the file, and a
wrong key or value is a clean message. A command gives the keys it knows.
The connection string and the secrets are never read from a file.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

import click

from beanie._env_names import EnvName

F = TypeVar("F", bound=Callable[..., Any])

# The environment variable that names the file (the first is the common one).
CONFIG_ENV = (EnvName.CONFIG,)

_KEYS_REFUSED = (
    "encryption keys do not belong in a config file; use --keys-file, "
    f"--keys-env, or set {EnvName.KEYS}"
)

REFUSED_KEYS = {
    "uri": "the connection string does not belong in a file; use "
    "--connection-string-env or --connection-string-file on the command line",
    "uri_env": "give the connection options on the command line",
    "uri_file": "give the connection options on the command line",
    "keys": _KEYS_REFUSED,
    "keys_file": _KEYS_REFUSED,
    "keys_env": _KEYS_REFUSED,
}
KIND_WORDS = {
    str: "text",
    int: "a number",
    float: "a number",
    bool: "true or false",
    list: "a list of text",
}


def fits(value: object, kind: type) -> bool:
    if kind is object:
        return True  # any value: the setting checks it itself
    if kind is bool:
        return isinstance(value, bool)
    if kind is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind is float:
        return isinstance(value, int | float) and not isinstance(value, bool)
    if kind is list:
        return isinstance(value, list) and all(
            isinstance(v, str) for v in value
        )
    return isinstance(value, kind)


def _choice_words(values: Sequence[str]) -> str:
    return ", ".join(values[:-1]) + f" or {values[-1]}"


# the validated settings of the file, by the name of the option
META_KEY = "beanie.config"

Keys = Mapping[str, tuple[str, type]]


@dataclass(frozen=True, slots=True)
class ConfigSpec:
    """
    What one command accepts in its file.

    `keys` are the top level keys, `sections` the keys inside a `[section]`;
    both map a key to (the option it stands for, the kind of value).
    `choices` lists the words an option may hold, and `refused` gives a
    message for keys and sections the command does not take.
    """

    keys: Keys
    sections: Mapping[str, Keys] = field(default_factory=dict)
    choices: Mapping[str, Sequence[str]] = field(default_factory=dict)
    refused: Mapping[str, str] = field(default_factory=dict)
    ignored: Callable[[], ConfigSpec] | None = None


def admin_config_spec() -> ConfigSpec:
    """The `beanie admin` config spec, used by `beanie mcp` for a shared file."""
    from beanie.executors._admin_server import CONFIG_SPEC

    return CONFIG_SPEC


def mcp_config_spec() -> ConfigSpec:
    """The `beanie mcp` config spec, used by `beanie admin` for a shared file."""
    from beanie.executors._mcp_server import CONFIG_SPEC

    return CONFIG_SPEC


@dataclass(frozen=True, slots=True)
class Setting:
    """
    One operational setting of both doors, declared once.

    The name is the field of the config class (`DoorSettings`), the key in the
    TOML file and, with dashes, the flag on the command line. `section` is the
    table of the key in the file. The value is checked by the field of the
    config class, the same in every way.
    """

    name: str
    kind: type
    help: str
    section: str
    # the key in the file when it is not the name (`[tls] cert` is `tls_cert`)
    toml: str | None = None
    choices: tuple[str, ...] = ()
    # False where the command has its own hand-written option (host, port)
    cli: bool = True

    @property
    def flag(self) -> str:
        return "--" + self.name.replace("_", "-")

    @property
    def key(self) -> str:
        return self.toml or self.name


_NAMES = " Repeatable; the same as `{key}` in the config file."
OPERATIONAL: tuple[Setting, ...] = (
    Setting(
        "select_names",
        list,
        "An exact collection name that stays visible; none given: all."
        + _NAMES.format(key="[policy] select_names"),
        "policy",
    ),
    Setting(
        "select_prefixes",
        list,
        "A collection name prefix that stays visible; none given: all."
        + _NAMES.format(key="[policy] select_prefixes"),
        "policy",
    ),
    Setting(
        "exclude_names",
        list,
        "An exact collection name to hide; wins over a selection."
        + _NAMES.format(key="[policy] exclude_names"),
        "policy",
    ),
    Setting(
        "exclude_prefixes",
        list,
        "A collection name prefix to hide; wins over a selection."
        + _NAMES.format(key="[policy] exclude_prefixes"),
        "policy",
    ),
    Setting(
        "default_limit",
        int,
        "Rows a read returns when it names no limit.",
        "policy",
    ),
    Setting(
        "max_limit",
        int,
        "The most rows one answer may have.",
        "policy",
    ),
    Setting(
        "max_time_ms",
        int,
        "The time limit of every query, in milliseconds.",
        "policy",
    ),
    Setting(
        "max_scan_docs",
        int,
        "Refuse a query that reads all of a collection larger than this.",
        "policy",
    ),
    Setting(
        "max_affected",
        int,
        "The most documents one write may change.",
        "policy",
    ),
    Setting(
        "allow_hard_delete",
        bool,
        "Let a delete remove the rows of a soft delete collection for good.",
        "policy",
    ),
    Setting(
        "service_collection",
        str,
        "The collection that holds users, roles, tokens and the journal.",
        "policy",
    ),
    Setting(
        "history",
        bool,
        "Keep the journal of changes (every run keeps it unless told not "
        "to; the local run keeps it in memory and loses it at a restart).",
        "policy",
    ),
    Setting(
        "history_ttl",
        str,
        "How long a journal entry is kept: an ISO 8601 span such as P365D, "
        "or forever.",
        "policy",
    ),
    Setting(
        "history_memory_entries",
        int,
        "How many journal entries the local run keeps in memory before "
        "dropping the oldest.",
        "policy",
    ),
)

SERVER_SETTINGS: tuple[Setting, ...] = (
    Setting("host", str, "The address to listen on.", "server", cli=False),
    Setting("port", int, "The port to listen on.", "server", cli=False),
    Setting(
        "proxy_headers",
        bool,
        "Behind a reverse proxy: take the client address from "
        "X-Forwarded-For (and X-Forwarded-Proto) when the request comes from "
        "a proxy named in --forwarded-allow-ips. Same as uvicorn.",
        "server",
    ),
    Setting(
        "forwarded_allow_ips",
        str,
        "The addresses of the proxies whose forwarded headers are trusted: a "
        "comma separated list, or '*' for every one (only if nothing but "
        "your proxy can reach the port). Same as uvicorn.",
        "server",
    ),
    Setting(
        "allowed_hosts",
        list,
        "A host name the server answers to; repeatable.",
        "tls",
        toml="allow_hosts",
    ),
)


def sections_of(
    *groups: tuple[Setting, ...],
) -> dict[str, Keys]:
    """The keys of every section of the file for the settings of a command,
    each as key -> (option, kind): the one place the file is derived from."""
    found: dict[str, dict[str, tuple[str, type]]] = {}
    for setting in (s for group in groups for s in group):
        found.setdefault(setting.section, {})[setting.key] = (
            setting.name,
            setting.kind,
        )
    return dict(found)


# what `shared_settings` reads for both commands, by name
SHARED_NAMES = (*(s.name for s in OPERATIONAL), "collections", "allowed_hosts")


def _remember(
    ctx: click.Context, param: click.Parameter, value: object
) -> None:
    """Keep what the flag or the file gave, so `config_value` is the one
    place that knows it. The eager `--config` callback runs first and the
    flag callback after it, so a flag overwrites the value of the file."""
    if value is None or value == ():
        return
    found = ctx.meta.setdefault(META_KEY, {})
    found[param.name] = value


def operational_options(*groups: tuple[Setting, ...]) -> Callable[[F], F]:
    """Add the flag of every setting of the groups to a command. A flag not
    given stays None, so the file, then the default of the config, decide."""

    def add(function: F) -> F:
        for setting in reversed(
            [s for group in groups for s in group if s.cli]
        ):
            words: dict[str, Any] = {
                "help": setting.help,
                "default": None,
                "callback": _remember,
                "expose_value": False,
            }
            if setting.kind is bool:
                names = f"{setting.flag}/--no-{setting.flag[2:]}"
                option = click.option(names, setting.name, **words)
            elif setting.kind is list:
                option = click.option(
                    setting.flag, setting.name, multiple=True, **words
                )
            elif setting.choices:
                option = click.option(
                    setting.flag,
                    setting.name,
                    type=click.Choice(setting.choices),
                    **words,
                )
            else:
                option = click.option(
                    setting.flag, setting.name, type=setting.kind, **words
                )
            function = option(function)
        return function

    return add


def shared_settings(ctx: click.Context) -> dict[str, Any]:
    """
    The settings `beanie admin` and `beanie mcp` have in common, as the
    arguments of both configs: the limits and the visible collections, the
    journal, the service collection and the `[collections.NAME]` rules. Only
    what the file says is given, so a default is the default of the config.
    A `history_ttl` that is not a time span stops the start with the fix.
    """
    from beanie.exceptions._access import AccessError
    from beanie.platform.access._journal import parse_toml_ttl

    found = {
        name: value
        for name in SHARED_NAMES
        if (value := config_value(ctx, name)) is not None
    }
    raw = config_value(ctx, "history_ttl")
    if raw is not None:
        try:
            found["history_ttl"] = parse_toml_ttl(raw)
        except AccessError as error:
            raise click.ClickException(str(error)) from error
    return found


def config_value(ctx: click.Context, option: str, default: Any = None) -> Any:
    """A setting from the file, or the default when the file does not say."""
    found = ctx.meta.get(META_KEY, {})
    return found.get(option, default)


def read_config(
    ctx: click.Context, path: str | None, spec: ConfigSpec
) -> None:
    """
    Read the config file, so a flag on the command line still wins.

    The settings go into the defaults of the command (for an option the
    command has) and are kept for `config_value` (for a setting that has no
    flag).
    """
    if path is None:
        return
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        raise click.ClickException(
            f"the config file {path} does not exist"
        ) from None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise click.ClickException(f"cannot read {path}: {error}") from error
    peer = spec.ignored() if spec.ignored is not None else None
    blocked = {
        **REFUSED_KEYS,
        **(peer.refused if peer is not None else {}),
        **spec.refused,
    }
    found: dict[str, object] = {}
    discarded: dict[str, object] = {}
    for key, value in data.items():
        if key in blocked:
            raise click.ClickException(f"{path}: {key}: {blocked[key]}")
        if key == "collections":
            found["collections"] = _collection_tables(path, value)
            continue
        if isinstance(value, dict):
            if key in spec.sections:
                _read_section(
                    path,
                    key,
                    value,
                    spec,
                    blocked,
                    found,
                    peer=peer,
                    discarded=discarded,
                )
            elif peer is not None and key in peer.sections:
                _read_section(path, key, value, peer, blocked, discarded)
            else:
                peer_sections = peer.sections if peer is not None else ()
                known_sections = sorted(
                    {
                        *(n for n in spec.sections if "." not in n),
                        *(n for n in peer_sections if "." not in n),
                    }
                )
                raise click.ClickException(
                    f"{path}: [{key}] is not a section; the sections are "
                    + ", ".join(f"[{name}]" for name in known_sections)
                )
            continue
        if key not in spec.keys and peer is not None and key in peer.keys:
            _take(path, key, key, value, peer.keys, peer, discarded)
            continue
        _take(path, key, key, value, spec.keys, spec, found)
    param_names = {
        param.name
        for param in ctx.command.params
        # a flag without a value of its own (the settings of `OPERATIONAL`)
        # is kept in `META_KEY`: its name may be a subcommand's too
        if param.name is not None and param.expose_value
    }
    defaults = {
        option: value
        for option, value in found.items()
        if option in param_names
    }
    ctx.default_map = {**(ctx.default_map or {}), **defaults}
    ctx.meta[META_KEY] = {**ctx.meta.get(META_KEY, {}), **found}


def _read_section(
    path: str,
    key: str,
    value: Mapping[str, object],
    spec: ConfigSpec,
    blocked: Mapping[str, str],
    target: dict[str, object],
    *,
    peer: ConfigSpec | None = None,
    discarded: dict[str, object] | None = None,
) -> None:
    peer_known = peer.sections.get(key) if peer is not None else None
    for inner, item in value.items():
        if isinstance(item, dict) and f"{key}.{inner}" in spec.sections:
            for deeper, leaf in item.items():
                if deeper in blocked:
                    raise click.ClickException(
                        f"{path}: [{key}.{inner}] {deeper}: {blocked[deeper]}"
                    )
                _take(
                    path,
                    f"[{key}.{inner}] {deeper}",
                    deeper,
                    leaf,
                    spec.sections[f"{key}.{inner}"],
                    spec,
                    target,
                )
            continue
        label = f"[{key}] {inner}"
        if inner in blocked:
            raise click.ClickException(f"{path}: {label}: {blocked[inner]}")
        if (
            inner not in spec.sections[key]
            and peer is not None
            and peer_known is not None
            and inner in peer_known
            and discarded is not None
        ):
            _take(path, label, inner, item, peer_known, peer, discarded)
            continue
        _take(path, label, inner, item, spec.sections[key], spec, target)


def _collection_tables(path: str, value: object) -> object:
    from beanie.exceptions._access import AccessError
    from beanie.platform.access._collection_rules import read_collection_tables

    try:
        return read_collection_tables(value, path)
    except AccessError as error:
        raise click.ClickException(str(error)) from error


def _take(
    path: str,
    label: str,
    key: str,
    value: object,
    known: Keys,
    spec: ConfigSpec,
    found: dict[str, object],
) -> None:
    if key not in known:
        raise click.ClickException(
            f"{path}: {label} is not a setting; the settings are "
            + ", ".join(sorted(known))
        )
    option, kind = known[key]
    allowed = spec.choices.get(option)
    if not fits(value, kind):
        if allowed is not None:
            quoted = _choice_words([f'"{w}"' for w in allowed])
            raise click.ClickException(
                f"{path}: {label} must be {KIND_WORDS[kind]} "
                f"(use {key} = {quoted})"
            )
        raise click.ClickException(
            f"{path}: {label} must be {KIND_WORDS[kind]}"
        )
    if allowed is not None and value not in allowed:
        raise click.ClickException(
            f"{path}: {label} must be {_choice_words(allowed)}"
        )
    found[option] = tuple(value) if isinstance(value, list) else value

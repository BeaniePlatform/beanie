import asyncio
import functools
import os
import re
import tomllib
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import click
from pymongo.errors import PyMongoError

from beanie._deprecation import warn_deprecated
from beanie._env_names import DB_ENV_NAMES, URI_ENV_NAMES, EnvName
from beanie._odm.fields.encrypted import Keys
from beanie._odm.utils.driver_errors import wrap as wrap_driver_error
from beanie._odm.utils.error_text import with_hint
from beanie._text import comma_list
from beanie.exceptions import BeanieError
from beanie.exceptions._migrations import (
    MigrationSettingsError,
)
from beanie.executors._common import (
    copy_file,
    env_name,
    keys_hint,
    keys_options,
    make_folder,
    one_spelling,
    resolve_keys,
    uri_from_flags,
    write_text_file,
)
from beanie.migrations import _template as template
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import RunningDirections, RunningMode
from beanie.migrations._runner import MigrationNode, logger

_MIGRATION_NAME = re.compile(r"[A-Za-z0-9_]+")


# the names that 2.2.0 released for settings that have another main name now
_RELEASED_NAMES = {
    "connection_string": "connection_uri",
    "database": "database_name",
    "out": "path",
}
_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}

# where each setting can be given, for the messages
_WHERE = {
    "connection_string": ("--connection-string", EnvName.URI),
    "database": ("--database", EnvName.DB),
    "out": ("--out", "BEANIE_OUT"),
    "ignore_files": ("--ignore-file", "BEANIE_IGNORE_FILES"),
}


def _to_bool(value: Any, source: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise MigrationSettingsError(
        f"{source} must be true or false (also 1, 0, yes, no, on, off), "
        f"got {value!r}",
        hint="Write true or false, for example --use-transaction or --no-use-transaction.",
    )


def _to_int(value: Any, source: str) -> int:
    if not isinstance(value, bool | float):
        try:
            return int(value)
        except (TypeError, ValueError):
            pass
    raise MigrationSettingsError(
        f"{source} must be a whole number, got {value!r}",
        hint="Give a whole number, for example 1.",
    ) from None


def _to_str(value: Any, source: str) -> str:
    if isinstance(value, str):
        return value
    raise MigrationSettingsError(
        f"{source} must be text, got {value!r}",
        hint="Write a text value in quotes.",
    )


def _to_path(value: Any, source: str) -> Path:
    if isinstance(value, str | os.PathLike):
        return Path(value)
    raise MigrationSettingsError(
        f"{source} must be a folder path, got {value!r}",
        hint='Write a folder path as text, for example "migrations".',
    )


class MigrationSettings:
    """The settings of `beanie migrate`. A value given to the constructor
    (the command line) wins over the environment, and the environment wins
    over `[tool.beanie.migrations]` in pyproject.toml. A value counts as
    given when it is not None, so an explicit `False` or `0` is kept; an
    empty text in the environment counts as not set."""

    def __init__(
        self,
        *,
        direction: RunningDirections | str | None = None,
        distance: int | str | None = None,
        connection_string: str | None = None,
        database: str | None = None,
        out: str | Path | None = None,
        allow_index_dropping: bool | str | None = None,
        use_transaction: bool | str | None = None,
        ignore_files: Sequence[str] | None = None,
        keys: Keys | None = None,
        connection_uri: str | None = None,
        database_name: str | None = None,
        path: str | Path | None = None,
    ) -> None:
        # connection_uri, database_name and path are the names of 2.2.0; they
        # still work and warn (see `_named`)
        given = {
            "direction": direction,
            "distance": distance,
            "connection_string": connection_string,
            "database": database,
            "out": out,
            "allow_index_dropping": allow_index_dropping,
            "use_transaction": use_transaction,
            "ignore_files": ignore_files,
            "connection_uri": connection_uri,
            "database_name": database_name,
            "path": path,
        }
        options = {k: v for k, v in given.items() if v is not None}
        raw_direction = self._pick(options, "direction")
        self.direction: RunningDirections = (
            RunningDirections.FORWARD
            if raw_direction is None
            else _checked_direction(raw_direction)
        )
        self.distance: int = _checked_distance(
            self._number(options, "distance")
        )
        self.connection_string: str = _to_str(
            *self._required(options, "connection_string")
        )
        self.database: str = _to_str(*self._required(options, "database"))
        self.out: Path = _to_path(*self._required(options, "out"))
        self.allow_index_dropping: bool = self._flag(
            options, "allow_index_dropping"
        )
        self.use_transaction: bool = self._flag(
            options, "use_transaction", default=True
        )
        self.ignore_files_source: str
        self.ignore_files: list[str]
        self.ignore_files, self.ignore_files_source = self._file_names(options)
        self.keys: Keys | None = keys

    @property
    def connection_uri(self) -> str:
        """The name of 2.2.0 for `connection_string`."""
        warn_deprecated("connection_uri", "connection_string")
        return self.connection_string

    @property
    def database_name(self) -> str:
        """The name of 2.2.0 for `database`."""
        warn_deprecated("database_name", "database")
        return self.database

    @property
    def path(self) -> Path:
        """The name of 2.2.0 for `out`."""
        warn_deprecated("path", "out")
        return self.out

    @classmethod
    def _pick(cls, kwargs: dict[str, Any], field_name: str) -> Any:
        """The value and where it came from, as the first that is set."""
        return cls._source(kwargs, field_name)[0]

    @classmethod
    def _source(
        cls, kwargs: dict[str, Any], field_name: str
    ) -> tuple[Any, str]:
        given = cls._named(kwargs, field_name, "the options")
        if given is not None:
            return given, f"the option {field_name}"
        found = env_name(cls._env_names(field_name))
        if found is not None:
            return os.environ[found], found
        toml_value = cls.get_from_toml(field_name)
        if toml_value is not None:
            return toml_value, f"{field_name} in pyproject.toml"
        return None, field_name

    @staticmethod
    def _named(container: dict[str, Any], field_name: str, where: str) -> Any:
        """The value of a setting by its main name or by the name of 2.2.0
        (`connection_uri` for `connection_string`, ...), which warns. Both
        names given are refused, so nothing is dropped without a word."""
        old = _RELEASED_NAMES.get(field_name)
        value = container.get(field_name)
        released = container.get(old) if old is not None else None
        if value is not None and released is not None:
            raise MigrationSettingsError(
                f"{field_name} and {old} ({where}) are the same setting: "
                f"give only {field_name}",
                hint="Give the setting once: remove the old name and keep the new one.",
            )
        if released is not None and old is not None:
            warn_deprecated(old, field_name)
            return released
        return value

    @classmethod
    def _required(
        cls, kwargs: dict[str, Any], field_name: str
    ) -> tuple[Any, str]:
        value, source = cls._source(kwargs, field_name)
        if value is None or value == "":
            option, variable = _WHERE[field_name]
            raise MigrationSettingsError(
                f"{field_name} is not set. Give it with {option}, with the "
                f"environment variable {variable}, or as {field_name} in "
                "[tool.beanie.migrations] of pyproject.toml.",
                hint="Give it with the option, the environment variable or pyproject.toml, for example --out migrations.",
            )
        return value, source

    @classmethod
    def _number(cls, kwargs: dict[str, Any], field_name: str) -> int:
        value, source = cls._source(kwargs, field_name)
        return 0 if value is None else _to_int(value, source)

    @classmethod
    def _flag(
        cls, kwargs: dict[str, Any], field_name: str, default: bool = False
    ) -> bool:
        value, source = cls._source(kwargs, field_name)
        return default if value is None else _to_bool(value, source)

    @classmethod
    def _file_names(cls, kwargs: dict[str, Any]) -> tuple[list[str], str]:
        """The names of the files this run leaves out: the first source that
        is set decides (the option, the variable, then pyproject.toml), the
        lists are not merged. The names are checked and a name given twice
        counts once. The words for the source come with the names."""
        value, source = cls._source_of_names(kwargs)
        if value is None:
            return [], source
        if not isinstance(value, list | tuple) or not all(
            isinstance(name, str) and name for name in value
        ):
            raise MigrationSettingsError(
                f"ignore_files ({source}) must be a list of file names "
                f'such as ["20240101_first.py"], got {value!r}',
                hint='Write a list of file names, for example ignore_files = ["20240101_first.py"].',
            )
        names = list(value)
        return list(dict.fromkeys(names)), source

    @classmethod
    def _source_of_names(cls, kwargs: dict[str, Any]) -> tuple[Any, str]:
        if kwargs.get("ignore_files") is not None:
            return kwargs["ignore_files"], "the option --ignore-file"
        for name in cls._env_names("ignore_files"):
            names = comma_list(os.environ.get(name, ""))
            if names:
                return names, f"the variable {name}"
        toml_value = cls.get_from_toml("ignore_files")
        if toml_value is not None:
            return toml_value, "the setting ignore_files in pyproject.toml"
        return None, "none"

    @staticmethod
    def _env_names(field_name: str) -> list[str]:
        if field_name == "connection_string":
            return list(URI_ENV_NAMES)
        if field_name == "database":
            return list(DB_ENV_NAMES)
        if field_name == "out":
            return ["BEANIE_OUT", "BEANIE_PATH"]
        return [f"BEANIE_{field_name.upper()}"]

    @staticmethod
    def get_from_toml(field_name: str) -> Any:
        pyproject = Path("pyproject.toml")
        if not pyproject.is_file():
            return None
        try:
            stat_info = pyproject.stat()
            parsed = _read_pyproject(
                str(pyproject.resolve()),
                stat_info.st_mtime_ns,
                stat_info.st_size,
            )
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            raise MigrationSettingsError(
                f"pyproject.toml cannot be read: {error}",
                hint="Check the syntax and permissions of pyproject.toml.",
            ) from error
        table: Any = parsed
        for section in ("tool", "beanie", "migrations"):
            if not isinstance(table, dict):
                return None
            table = table.get(section)
            if table is None:
                return None
        if not isinstance(table, dict):
            return None
        return MigrationSettings._named(table, field_name, "pyproject.toml")


@functools.lru_cache(maxsize=4)
def _read_pyproject(path: str, mtime_ns: int, size: int) -> dict[str, Any]:
    """The parsed pyproject.toml. The settings ask for one field at a time (up
    to eight times in a run), so the file is parsed once for as long as it
    does not change (its time and size are part of the key)."""
    with Path(path).open("rb") as handle:
        return tomllib.load(handle)


def _checked_direction(value: Any) -> RunningDirections:
    try:
        return RunningDirections(value)
    except ValueError:
        allowed = " and ".join(item.value for item in RunningDirections)
        raise MigrationSettingsError(
            f"direction must be one of {allowed}, got {value!r}",
            hint="Use one of the listed directions, for example --forward or --backward.",
        ) from None


def _checked_distance(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise MigrationSettingsError(
            f"distance must be a whole number, got {value!r}",
            hint="Give a whole number, for example --distance 1.",
        )
    if value < 0:
        raise MigrationSettingsError(
            f"distance must be 0 (all) or a positive number, got {value}",
            hint="Give 0 for all, or a positive number, for example --distance 1.",
        )
    return value


def _warn_about_ignored(settings: MigrationSettings) -> None:
    """One warning for a run that leaves files out, so a variable that was
    forgotten in a deployment shows up in the log."""
    if not settings.ignore_files:
        return
    names = ", ".join(sorted(settings.ignore_files))
    source = settings.ignore_files_source
    logger.warning(
        "Ignoring migration files: %s (from %s). Ignored files are not run "
        "and not marked as applied or undone. Remove %s when they are no "
        "longer needed.",
        names,
        source,
        source,
    )


async def run_migrate(settings: MigrationSettings) -> None:
    direction = _checked_direction(settings.direction)
    distance = _checked_distance(settings.distance)
    mode = RunningMode(direction=direction, distance=distance)
    context = MigrationContext.open(
        settings.connection_string, settings.database, keys=settings.keys
    )
    try:
        with keys_hint():
            root = await MigrationNode.build(
                settings.out,
                context,
                skip_files=settings.ignore_files,
            )
            await root.run(
                mode=mode,
                allow_index_dropping=settings.allow_index_dropping,
                use_transaction=settings.use_transaction,
                before_start=lambda: _warn_about_ignored(settings),
            )
    finally:
        await context.close()


def _uri_from_options(
    uri: str | None, uri_env: str | None, uri_file: str | None
) -> str | None:
    """The URI given on the command line, None when none is given, so the
    settings read their own environment variables and pyproject.toml."""
    return uri_from_flags(uri, uri_env, uri_file, click.UsageError)


@click.command("run", help="Roll migrations forward or backward.")
@click.option(
    "--forward",
    is_flag=True,
    default=False,
    help="Roll the migrations forward. This is default",
)
@click.option(
    "--backward",
    is_flag=True,
    default=False,
    help="Roll the migrations backward",
)
@click.option(
    "-d",
    "--distance",
    required=False,
    help="How many migrations should be done since the current? "
    "0 - all the migrations. Default is 0",
)
@click.option(
    "--connection-string",
    "connection_string",
    required=False,
    type=str,
    help="MongoDB connection string. Visible in process lists, so prefer "
    "--connection-string-env or --connection-string-file.",
)
@click.option(
    "--connection-string-env",
    required=False,
    type=str,
    help="Name of the environment variable that holds the connection string.",
)
@click.option(
    "--connection-string-file",
    required=False,
    type=click.Path(exists=True, dir_okay=False),
    help="File whose content is the connection string.",
)
@click.option("-uri", "old_uri", hidden=True, default=None)
@click.option(
    "--connection-uri", "old_connection_uri", hidden=True, default=None
)
@click.option(
    "--database",
    "database",
    required=False,
    type=str,
    help="Database name",
)
@click.option("-db", "old_db", hidden=True, default=None)
@click.option(
    "--database_name", "old_database_name", hidden=True, default=None
)
@click.option(
    "--out",
    "out",
    required=False,
    type=str,
    help="The folder with the migrations",
)
@click.option("-p", "old_p", hidden=True, default=None)
@click.option("--path", "old_path", hidden=True, default=None)
@click.option(
    "--ignore-file",
    "ignore_files",
    multiple=True,
    type=str,
    help="Leave this migration file out of the run: it is not loaded. Give "
    "the file name with the suffix, for example 20240101_init.py. Repeat "
    "the option for more files. A file that the run has to run or undo "
    "cannot be ignored.",
)
@click.option(
    "--allow-index-dropping/--forbid-index-dropping",
    required=False,
    default=None,
    help="The allow flag lets Beanie remove every index that sits in a "
    "collection touched by a migration class but is not declared by that "
    "class, and that includes indexes declared by the models of the "
    "application itself. When neither flag is given, the value is taken "
    "from the environment variable or from pyproject.toml. The default is "
    "that dropping is forbidden.",
)
@click.option(
    "--use-transaction/--no-use-transaction",
    required=False,
    default=None,
    help="Run each migration inside a MongoDB transaction or unwrapped. "
    "When neither flag is given, the value is taken from "
    "BEANIE_USE_TRANSACTION or pyproject.toml. Defaults to using a "
    "transaction (requires a replica set or mongos).",
)
@keys_options
def migrate(
    forward: bool = False,
    backward: bool = False,
    distance: str | None = None,
    connection_string: str | None = None,
    connection_string_env: str | None = None,
    connection_string_file: str | None = None,
    old_uri: str | None = None,
    old_connection_uri: str | None = None,
    database: str | None = None,
    old_db: str | None = None,
    old_database_name: str | None = None,
    out: str | None = None,
    old_p: str | None = None,
    old_path: str | None = None,
    ignore_files: tuple[str, ...] = (),
    allow_index_dropping: bool | None = None,
    use_transaction: bool | None = None,
    keys_file: str | None = None,
    keys_env: str | None = None,
) -> None:
    if forward and backward:
        raise click.UsageError(
            "Give either --forward or --backward, not both."
        )
    direction: str | None = (
        "FORWARD" if forward else ("BACKWARD" if backward else None)
    )
    raw_uri = one_spelling(
        "--connection-string",
        connection_string,
        [("-uri", old_uri), ("--connection-uri", old_connection_uri)],
    )
    resolved_uri = _uri_from_options(
        raw_uri, connection_string_env, connection_string_file
    )
    resolved_keys = resolve_keys(keys_file, keys_env, error=click.UsageError)
    resolved_database = one_spelling(
        "--database",
        database,
        [("-db", old_db), ("--database_name", old_database_name)],
    )
    resolved_out = one_spelling(
        "--out",
        out,
        [("-p", old_p), ("--path", old_path)],
    )
    try:
        settings = MigrationSettings(
            direction=direction,
            distance=distance,
            connection_string=resolved_uri,
            database=resolved_database,
            out=resolved_out,
            allow_index_dropping=allow_index_dropping,
            use_transaction=use_transaction,
            ignore_files=list(ignore_files) if ignore_files else None,
            keys=resolved_keys,
        )
    except MigrationSettingsError as error:
        raise click.UsageError(with_hint(error)) from error
    try:
        asyncio.run(run_migrate(settings))
    except BeanieError as error:
        raise click.ClickException(with_hint(error)) from error
    except PyMongoError as error:
        raise click.ClickException(
            with_hint(cast(BeanieError, wrap_driver_error(error)))
        ) from error


@click.command("new", help="Create an empty migration file in a folder.")
@click.option("-n", "--name", required=True, type=str, help="Migration name")
@click.option(
    "--out",
    "out",
    required=False,
    type=str,
    help="The folder to put the migration in (required)",
)
@click.option("-p", "old_p", hidden=True, default=None)
@click.option("--path", "old_path", hidden=True, default=None)
@click.option(
    "--create",
    is_flag=True,
    default=False,
    help="Create the folder when it does not exist. Without this option a "
    "folder that does not exist is refused, so a typo in the path does not "
    "make a new folder.",
)
def new_migration(
    name: str,
    out: str | None = None,
    old_p: str | None = None,
    old_path: str | None = None,
    create: bool = False,
) -> None:
    out = one_spelling("--out", out, [("-p", old_p), ("--path", old_path)])
    if out is None:
        raise click.UsageError("Missing option '--out'.")
    if not _MIGRATION_NAME.fullmatch(name):
        raise click.BadParameter(
            "use letters, digits and underscores only: the name becomes "
            "part of a file name",
            param_hint="--name",
        )
    directory = Path(out)
    _write_migration_file(directory, name, None, create)


def _write_migration_file(
    directory: Path, name: str, text: str | None, create: bool
) -> Path:
    """Put a migration file named `<timestamp>_<name>.py` into `directory`:
    the template when `text` is None. The folder is made with `create`."""
    if directory.exists() and not directory.is_dir():
        raise click.UsageError(f"{directory} is not a folder")
    if not directory.exists():
        if not create:
            raise click.ClickException(
                f"The migration folder {directory} does not exist. Check "
                "the path given with --out, or add --create to make the folder."
            )
        make_folder(directory, "the migration folder")
        click.echo(f"Created the folder {directory}")
    timestamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    path = directory / f"{timestamp}_{name}.py"
    if path.exists():
        raise click.ClickException(
            f"{path} exists already (one file per second): run the command "
            "again in a second"
        )
    if text is None:
        copy_file(template.__file__, path, "the migration")
    else:
        write_text_file(path, text, "the migration")
    return path


migrations_group = click.Group(
    "migrations",
    help="Run and create database migrations.",
    commands={"run": migrate, "new": new_migration},
)


def __getattr__(name: str) -> Any:
    """The names the root command had in this module before `cli.py`; they
    still work and warn."""
    if name in ("migrations", "main"):
        from beanie.executors import cli

        warn_deprecated(
            f"beanie.executors.migrate.{name}",
            "beanie.executors.cli."
            + ("cli" if name == "migrations" else name),
        )
        return cli.cli if name == "migrations" else cli.main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "MigrationSettings",
    "run_migrate",
]

"""`beanie compat check` and `beanie compat upgrade`: the stored service keys
of 2.x data."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

import click
from pymongo.errors import ConfigurationError, PyMongoError

from beanie._env_names import DB_ENV_NAMES
from beanie._odm.utils.error_text import scrub_uri, with_hint
from beanie.compat import (
    CompatReport,
    RenameResult,
    rename,
    scan,
)
from beanie.compat._rename import OnConflict
from beanie.compat._text import migration_text
from beanie.exceptions import MigrationError
from beanie.executors._common import (
    connection_options,
    env_value,
    load_models_or_stop,
    open_client,
    resolve_uri,
)
from beanie.executors.migrate import _write_migration_file

_T = TypeVar("_T")
_CONFLICT: dict[str, OnConflict] = {
    "keep-new": "keep-new",
    "keep-old": "keep-old",
}


def _models_option(function: Callable[..., Any]) -> Callable[..., Any]:
    options = [
        click.option(
            "--models",
            "model_modules",
            multiple=True,
            required=True,
            help="Dotted path of a module with Beanie documents, for "
            "example myapp.models. Repeatable.",
        ),
        click.option(
            "--v2-compatibility",
            is_flag=True,
            help="The classes store the service keys under the 2.x names "
            "(the flag of init_beanie).",
        ),
    ]
    for option in reversed(options):
        function = option(function)
    return function


def _run(
    action: Callable[[Any, list[type]], Awaitable[_T]],
    *,
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    database: str | None,
    connect_timeout_ms: int,
    model_modules: tuple[str, ...],
) -> _T:
    connection = resolve_uri(uri, uri_env, uri_file)
    models = load_models_or_stop(model_modules)

    async def work() -> _T:
        client = open_client(connection, connect_timeout_ms)
        try:
            name = database or env_value(DB_ENV_NAMES)
            try:
                target = (
                    client[name] if name else client.get_default_database()
                )
            except ConfigurationError as error:
                raise click.ClickException(
                    "no database: use --database, set BEANIE_DB, or put "
                    "the database in the connection string"
                ) from error
            return await action(target, models)
        finally:
            await client.close()

    try:
        return asyncio.run(work())
    except MigrationError as error:
        raise click.ClickException(with_hint(error)) from error
    except PyMongoError as error:
        raise click.ClickException(
            f"could not reach the database: {scrub_uri(str(error))}"
        ) from error


def render_report(report: CompatReport) -> str:
    """One line per key of a collection, then the verdict."""
    lines = []
    for name, collection in report.collections.items():
        classes = ", ".join(collection.classes)
        for key in collection.keys:
            if key.mode == "kept":
                said = f"stored under {key.new} (kept by the class)"
            else:
                said = (
                    f"{key.old_rows} rows with {key.old}, "
                    f"{key.new_rows} with {key.new}"
                )
            hint = {
                "upgrade": "-> run upgrade or set the key of the class",
                "conflict": f"CONFLICT: {key.both_rows} rows with both",
                "ok": "ok",
                "kept": "ok",
            }[key.mode]
            lines.append(f"collection {name} ({classes}): {said}   {hint}")
    lines.append(f"compatible: {str(report.compatible).lower()}")
    return "\n".join(lines) + "\n"


def report_json(report: CompatReport) -> str:
    return json.dumps(
        {
            "compatible": report.compatible,
            "conflicts": [
                {"collection": name, "key": key.key}
                for name, key in report.conflicts
            ],
            "collections": {
                name: {
                    "mode": collection.mode,
                    "classes": list(collection.classes),
                    "keys": {
                        key.key: {
                            "old": key.old,
                            "new": key.new,
                            "old_rows": key.old_rows,
                            "new_rows": key.new_rows,
                            "both_rows": key.both_rows,
                            "mode": key.mode,
                        }
                        for key in collection.keys
                    },
                }
                for name, collection in report.collections.items()
            },
        },
        indent=2,
    )


def render_rename(result: RenameResult, *, dry_run: bool = False) -> str:
    lines = []
    verb = "would rename" if dry_run or result.dry_run else "renamed"
    for name, keys in result.renamed.items():
        for key, count in keys.items():
            lines.append(f"collection {name}: {verb} {count} rows of {key}")
    for name, keys in result.removed.items():
        for key, count in keys.items():
            lines.append(
                f"collection {name}: {count} rows with both names lose {key}"
            )
    if not lines:
        lines.append("nothing to rename")
    return "\n".join(lines) + "\n"


@click.group(name="compat")
def compat_group() -> None:
    """Check and upgrade the stored service keys of 2.x data."""


@compat_group.command(name="check")
@connection_options
@_models_option
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "json"]),
    default="table",
    show_default=True,
)
def check_command(
    output_format: str, v2_compatibility: bool, **options: Any
) -> None:
    """Count the rows under the 2.x and the 3.0 names of the service keys.
    Reads only; the exit code is 1 when the data is not compatible."""
    report = _run(
        lambda database, models: scan(
            database, models, v2_compatibility=v2_compatibility
        ),
        **options,
    )
    text = (
        report_json(report)
        if output_format == "json"
        else render_report(report)
    )
    click.echo(text, nl=output_format == "json")
    if not report.compatible:
        raise SystemExit(1)


@compat_group.command(name="upgrade")
@connection_options
@_models_option
@click.option(
    "--out",
    required=True,
    type=str,
    help="The folder of the migrations: the file is written there.",
)
@click.option(
    "--create",
    is_flag=True,
    help="Make the folder when it does not exist.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Write nothing: say how many rows would move and show the file.",
)
@click.option(
    "--reverse",
    is_flag=True,
    help="Move the keys back to the 2.x names.",
)
@click.option(
    "--on-conflict",
    type=click.Choice(["keep-new", "keep-old"]),
    default=None,
    help="What to do with a row that has both names: keep the value of "
    "the 3.0 name or of the 2.x name. Without it such a row stops the "
    "command.",
)
def upgrade_command(
    out: str,
    create: bool,
    dry_run: bool,
    reverse: bool,
    on_conflict: str | None,
    v2_compatibility: bool,
    **options: Any,
) -> None:
    """Write a migration file that renames the 2.x service keys to the 3.0
    names (or back). The data is not changed: read the file, then run it
    with `beanie migrations run`. Idempotent: a run that stopped is
    finished by the next one."""
    conflict = _CONFLICT.get(on_conflict or "")
    result, used = _run(
        lambda database, models: _plan(
            database, models, v2_compatibility, reverse, conflict
        ),
        **options,
    )
    click.echo(render_rename(result, dry_run=True), nl=False)
    if not result.renamed and not result.removed:
        return
    text = migration_text(
        used,
        v2_compatibility=v2_compatibility,
        reverse=reverse,
        on_conflict=conflict,
        made_on=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )
    if dry_run:
        click.echo(text, nl=False)
        return
    directory = Path(out)
    path = _write_migration_file(directory, "compat_upgrade", text, create)
    click.echo(f"wrote {path}")
    click.echo("review it, then run: beanie migrations run --out " + out)


async def _plan(
    database: Any,
    models: list[type],
    v2_compatibility: bool,
    reverse: bool,
    on_conflict: OnConflict | None,
) -> tuple[RenameResult, list[type]]:
    result = await rename(
        database,
        models,
        v2_compatibility=v2_compatibility,
        reverse=reverse,
        dry_run=True,
        on_conflict=on_conflict,
    )
    return result, models

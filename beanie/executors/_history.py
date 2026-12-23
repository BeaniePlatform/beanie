"""The `history` command group, shared by `beanie mcp` and `beanie admin`."""

from __future__ import annotations

import asyncio
import getpass
import sys
from collections.abc import Callable

import click

from beanie._modes import Keep
from beanie._odm.utils.error_text import with_hint
from beanie._sensitive import _collection_of
from beanie.exceptions._access import AccessError
from beanie.executors._common import (
    Connection,
    guarded,
    load_models_or_stop,
    open_client,
    resolve_uri,
)
from beanie.executors._config import config_value
from beanie.platform.access._connect import pick_database
from beanie.platform.access._journal import parse_toml_ttl
from beanie.platform.access._retain import RetainReport, retain


@click.group("history")
def history_group() -> None:
    """Look after the journal of changes."""


def _has_terminal() -> bool:
    return sys.stdin.isatty()


def _ask_for_number(count: int) -> bool:
    """The number typed back, as for a permanent delete."""
    if not _has_terminal():
        return False
    typed = click.prompt(
        f"{count} entries are older than the new value and the database "
        f"will delete them within about a minute. Type {count} to go on",
        default="",
        show_default=False,
    )
    return typed.strip() == str(count)


def _print(report: RetainReport) -> None:
    click.echo(f"matched: {report.matched}")
    click.echo(f"would be stamped: {report.stamped}")
    click.echo(f"unchanged: {report.unchanged}")
    click.echo(f"skipped (own value): {report.skipped}")
    if report.skipped_collections:
        click.echo("  collections: " + ", ".join(report.skipped_collections))
    click.echo(f"would be deleted now: {report.delete_now}")
    if report.dry_run:
        click.echo("dry run: nothing was changed")


def resolve_operator(
    operator: str | None,
    lookup: Callable[[], str] = getpass.getuser,
) -> str:
    """Operator name for the journal, or a clear error when unavailable."""
    if operator is not None:
        cleaned = operator.strip()
        if not cleaned:
            raise click.ClickException(
                "operator name cannot be empty; give --operator NAME"
            )
        return cleaned
    try:
        return lookup()
    except (OSError, KeyError) as error:
        raise click.ClickException(
            "could not determine the current user name; give --operator NAME"
        ) from error


@history_group.command("retain")
@click.option(
    "--ttl",
    required=True,
    help="The value to give: an ISO 8601 duration such as P90D or P12W, or forever to keep without expiry.",
)
@click.option(
    "--only-missing",
    is_flag=True,
    help="Stamp only entries that have no expiry.",
)
@click.option(
    "--collection",
    "collections",
    multiple=True,
    help="Only the entries of this collection (repeatable); a model with a "
    "value of its own is then included.",
)
@click.option("--dry-run", is_flag=True, help="Count and change nothing.")
@click.option("--yes", is_flag=True, help="Do not ask before deleting.")
@click.option(
    "--operator",
    default=None,
    help="Operator name recorded in the journal (defaults to the current OS user).",
)
@click.pass_obj
def history_retain(
    connection: Connection,
    ttl: str,
    only_missing: bool,
    collections: tuple[str, ...],
    dry_run: bool,
    yes: bool,
    operator: str | None,
) -> None:
    """
    Apply a retention value to the entries that are already written.

    A changed history_ttl only reaches new entries. This sets expires_at to
    the time of the entry plus the value on the old ones, and the database
    deletes what is then past its time within about a minute.

    A collection that has its own history_ttl in the config ([collections.NAME]
    history_ttl) is left alone and listed as skipped; name it with
    --collection to give it this value too.
    """
    try:
        parsed = parse_toml_ttl(ttl)
    except AccessError as error:
        raise click.ClickException(with_hint(error)) from error
    if collections and connection.model_modules:
        models = load_models_or_stop(connection.model_modules)
        modeled = sorted({_collection_of(m) for m in models})
        known = set(modeled)
        for name in collections:
            if name not in known:
                available = ", ".join(modeled) or "none"
                raise click.ClickException(
                    f"there is no collection '{name}'. Collections: {available}."
                )
    span = None if parsed is Keep.FOREVER else parsed
    actor = resolve_operator(operator)
    uri = resolve_uri(connection.uri, connection.uri_env, connection.uri_file)
    rules = config_value(click.get_current_context(), "collections", {})
    # the collections with a `history_ttl` of their own keep it
    own = sorted(
        name for name, rule in rules.items() if rule.history_ttl is not None
    )

    async def run() -> RetainReport:
        client = open_client(uri, connection.timeout_ms)
        try:
            return await retain(
                pick_database(client, connection.database),
                span,
                service_collection=connection.collection,
                collections=collections,
                own=own,
                only_missing=only_missing,
                dry_run=dry_run,
                confirm=(lambda count: True) if yes else _ask_for_number,
                operator=actor,
            )
        finally:
            await client.close()

    report = guarded(lambda: asyncio.run(run()))
    if report is not None:
        _print(report)

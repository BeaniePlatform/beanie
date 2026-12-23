"""
The `beanie` command: one root group, with the parts loaded only when used.

    beanie migrations run | new     migrations
    beanie inspect | generate | diff    what is in the database
    beanie mcp | admin | embedding-worker    servers
    beanie auth keys new            a signing key for JWTs
    beanie compat check | upgrade   the stored service keys of 2.x data

`beanie --help` imports none of the heavy parts, so it is fast and works
without the optional dependencies. The names `beanie migrate` and
`beanie new-migration` of earlier versions still work: they are hidden, and
they say on stderr what to type instead.
"""

from __future__ import annotations

import copy
import importlib
import logging
import sys
from pathlib import Path
from typing import Any

import click

from beanie._deprecation import deprecation_text
from beanie.exceptions import MissingDependencyError

# name -> (module, attribute, help section)
_PARTS = {
    "migrations": (
        "beanie.executors.migrate",
        "migrations_group",
        "Migrations",
    ),
    "inspect": ("beanie.executors._introspect", "inspect_command", "Database"),
    "generate": (
        "beanie.executors._introspect",
        "generate_group",
        "Database",
    ),
    "diff": ("beanie.executors._introspect", "diff_command", "Database"),
    "sensitive": ("beanie.executors._report", "sensitive_command", "Database"),
    "mcp": ("beanie.executors._mcp_server", "mcp_command", "Servers"),
    "admin": ("beanie.executors._admin_server", "admin_command", "Servers"),
    "embedding-worker": (
        "beanie.executors._embedding_worker",
        "embedding_worker_command",
        "Servers",
    ),
    "notebook-runner": (
        "beanie.executors._notebook_runner",
        "notebook_runner_command",
        "Servers",
    ),
    "notebook": (
        "beanie.executors._notebook_login",
        "notebook_group",
        "Servers",
    ),
    "auth": ("beanie.executors._auth_cli", "auth_group", "Auth"),
    "compat": ("beanie.executors._compat", "compat_group", "Upgrade"),
}
_SHORT = {
    "migrations": "Run and create database migrations.",
    "inspect": "Read the structure of a live database.",
    "generate": "Write Beanie model code or a runnable app from a database.",
    "diff": "Compare a database with a saved schema or with your models.",
    "sensitive": "List the fields marked Sensitive in your models.",
    "mcp": "Serve a database to MCP clients.",
    "admin": "The admin panel, in a browser.",
    "embedding-worker": "Keep the vectors of one model up to date.",
    "notebook-runner": "Run admin notebooks in containers.",
    "notebook": "Tools for the notebook of the panel (login-plan, image describe and check).",
    "auth": "Tools for beanie.auth, such as a new JWT signing key.",
    "compat": "Check and upgrade the stored keys of 2.x data.",
}
# old name -> (new words to type, the part and command that does the work)
_OLD = {
    "migrate": ("beanie migrations run", "run"),
    "new-migration": ("beanie migrations new", "new"),
}


def _deprecated(command: click.Command, old: str, new: str) -> click.Command:
    """A hidden copy of a command under its old name, with a warning."""
    alias = copy.copy(command)
    alias.name = old
    alias.hidden = True
    real = command.callback
    if real is None:
        return alias

    def callback(*args: Any, **kwargs: Any) -> Any:
        click.echo(
            "warning: " + deprecation_text(f"beanie {old}", new),
            err=True,
        )
        return real(*args, **kwargs)

    alias.callback = callback
    return alias


class _RootGroup(click.Group):
    """A group that imports a command module when its command is asked for."""

    def list_commands(self, ctx: click.Context) -> list[str]:
        return list(_PARTS)

    def get_command(
        self, ctx: click.Context, cmd_name: str
    ) -> click.Command | None:
        if cmd_name in _PARTS:
            module, attribute, _ = _PARTS[cmd_name]
            try:
                return getattr(importlib.import_module(module), attribute)
            except MissingDependencyError as error:
                # The extra of this part is not installed: one line that
                # names it, not a traceback.
                raise click.ClickException(str(error)) from error
            except ImportError as error:
                from beanie.executors._common import missing_package_text

                raise click.ClickException(
                    missing_package_text(error)
                ) from error
        if cmd_name in _OLD:
            new, inner = _OLD[cmd_name]
            group = self.get_command(ctx, "migrations")
            if not isinstance(group, click.Group):
                return None
            command = group.get_command(ctx, inner)
            if command is not None:
                return _deprecated(command, cmd_name, new)
        return None

    def format_commands(
        self, ctx: click.Context, formatter: click.HelpFormatter
    ) -> None:
        sections: dict[str, list[tuple[str, str]]] = {}
        for name, (_, _, section) in _PARTS.items():
            sections.setdefault(section, []).append((name, _SHORT[name]))
        for section, rows in sections.items():
            with formatter.section(section):
                formatter.write_dl(rows)


@click.group(cls=_RootGroup)
@click.option(
    "--root",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Folder of the project, put on the import path once at start "
    "(default: the current folder).",
)
def cli(root: Path | None) -> None:
    """Beanie: migrations, schema tools, an admin panel and an MCP server."""
    folder = str(root or Path.cwd())
    if folder not in sys.path:
        sys.path.insert(0, folder)


def main() -> None:
    """The `beanie` console script: console logging, then the commands."""
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    cli()


if __name__ == "__main__":
    main()

__all__ = [
    "cli",
    "main",
]

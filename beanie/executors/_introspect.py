"""
`beanie inspect` and `beanie generate`: read a live database's structure and
turn it into a saved schema or into Beanie model code.

Both commands only ever read from the database.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeVar

import click
from pymongo.errors import ConfigurationError, PyMongoError

from beanie._env_names import DB_ENV_NAMES
from beanie._rights_patterns import Matcher, Name, Prefix
from beanie.exceptions import GenerationError, IntrospectionError
from beanie.executors._common import (
    connection_options,
    env_value,
    make_folder,
    names_callback,
    open_client,
    prefixes_callback,
    read_text_file,
    resolve_uri,
    write_text_file,
)
from beanie.platform.introspection import _codegen as codegen
from beanie.platform.introspection._diff import diff_schemas
from beanie.platform.introspection._inspector import inspect_database, scrub
from beanie.platform.introspection._ir import DatabaseSchema
from beanie.platform.introspection._models import from_models, load_models
from beanie.platform.introspection._sampler import (
    SampleOptions,
    parse_strategy,
)
from beanie.platform.introspection._select import matches as name_matches
from beanie.platform.introspection._serialize import dumps, loads

F = TypeVar("F", bound=Callable[..., Any])


def chosen(
    names: Sequence[Matcher], prefixes: Sequence[Matcher]
) -> list[Matcher]:
    """The matchers of the options of one kind of selection."""
    return [*names, *prefixes]


def _said(matcher: Matcher) -> str:
    if isinstance(matcher, Name):
        return repr(matcher.name)
    return f"a name that starts with {matcher.prefix!r}"


def selection_options(function: F) -> F:
    options = [
        click.option(
            "--collection",
            "-c",
            "collections",
            multiple=True,
            callback=names_callback,
            help="Collection to include, by its exact name. Repeatable.",
        ),
        click.option(
            "--collection-prefix",
            "collection_prefixes",
            multiple=True,
            callback=prefixes_callback,
            help="Include every collection whose name starts with this. "
            "Repeatable.",
        ),
        click.option(
            "--exclude",
            "excludes",
            multiple=True,
            callback=names_callback,
            help="Collection to leave out, by its exact name. Repeatable.",
        ),
        click.option(
            "--exclude-prefix",
            "exclude_prefixes",
            multiple=True,
            callback=prefixes_callback,
            help="Leave out every collection whose name starts with this. "
            "Repeatable.",
        ),
        click.option(
            "--strategy",
            type=click.Choice(["sample", "head", "recent", "full"]),
            default="sample",
            show_default=True,
            help="How documents are chosen. 'full' reads everything, "
            "bounded by --max-documents.",
        ),
        click.option(
            "--sample",
            "size",
            type=click.IntRange(min=1),
            default=1000,
            show_default=True,
            help="Documents to read for sample, head and recent.",
        ),
        click.option(
            "--max-documents",
            type=click.IntRange(min=1),
            default=None,
            help="Upper bound for --strategy full.",
        ),
        click.option(
            "--max-time-ms",
            type=click.IntRange(min=1),
            default=15_000,
            show_default=True,
            help="Time limit for every read.",
        ),
        click.option(
            "--ignore-validator",
            is_flag=True,
            help="Infer from documents even when a collection has a "
            "$jsonSchema validator.",
        ),
    ]
    for option in reversed(options):
        function = option(function)
    return function


async def _inspect(
    uri: str,
    database: str | None,
    only: Sequence[Matcher] | None,
    exclude: Sequence[Matcher],
    options: SampleOptions,
    use_validator: bool,
    timeout_ms: int,
) -> DatabaseSchema:
    client = open_client(uri, timeout_ms)
    try:
        name = database or env_value(DB_ENV_NAMES)
        try:
            target = client[name] if name else client.get_default_database()
        except ConfigurationError as error:
            raise click.ClickException(
                "no database: use --database, set BEANIE_DB, or put the "
                "database in the connection string"
            ) from error
        return await inspect_database(
            target,
            only=only,
            exclude=exclude,
            options=options,
            use_validator=use_validator,
        )
    finally:
        await client.close()


def _inspect_live(
    *,
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    database: str | None,
    connect_timeout_ms: int,
    collections: Sequence[Matcher],
    collection_prefixes: Sequence[Matcher],
    excludes: Sequence[Matcher],
    exclude_prefixes: Sequence[Matcher],
    strategy: str,
    size: int,
    max_documents: int | None,
    max_time_ms: int,
    ignore_validator: bool,
) -> DatabaseSchema:
    connection = resolve_uri(uri, uri_env, uri_file)
    try:
        options = SampleOptions(
            strategy=parse_strategy(strategy),
            size=size,
            max_documents=max_documents,
            max_time_ms=max_time_ms,
        )
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    only = chosen(collections, collection_prefixes) or None
    try:
        return asyncio.run(
            _inspect(
                connection,
                database,
                only,
                chosen(excludes, exclude_prefixes),
                options,
                not ignore_validator,
                connect_timeout_ms,
            )
        )
    except PyMongoError as error:
        raise click.ClickException(
            scrub(f"could not read the database: {error}")
        ) from error


@click.command(name="inspect")
@connection_options
@selection_options
@click.option(
    "--out",
    type=click.Path(dir_okay=False),
    default=None,
    help="Write the schema to this file instead of standard output. A file "
    "that exists is not replaced unless --force is given.",
)
@click.option(
    "--force", is_flag=True, help="Replace the --out file if it exists."
)
def inspect_command(out: str | None, force: bool, **options: Any) -> None:
    """Read a database's structure and print it as a JSON schema."""
    if out is not None and not force and os.path.lexists(out):
        raise click.ClickException(
            f"{out} exists, it was not touched (use --force to replace it)"
        )
    schema = _inspect_live(**options)
    text = dumps(schema)
    if out is None:
        click.echo(text, nl=False)
    else:
        write_text_file(out, text, "the schema")
        click.echo(f"wrote {out}", err=True)


def module_path(dotted: str, root: Path) -> Path:
    """File a dotted module path stands for, relative to `root`."""
    parts = dotted.split(".")
    if not all(part.isidentifier() for part in parts):
        raise click.ClickException(f"{dotted!r} is not a valid module path")
    package = root.joinpath(*parts, "__init__.py")
    if package.is_file():
        return package
    return root.joinpath(*parts[:-1], f"{parts[-1]}.py")


def _check_matches(
    schema: DatabaseSchema, patterns: Sequence[Matcher]
) -> None:
    for pattern in patterns:
        matches = [
            c
            for c in schema.collections
            if name_matches(c.name, [pattern], ())
        ]
        if not matches:
            raise click.ClickException(
                f"no collection matches {_said(pattern)}"
            )
        usable = [c for c in matches if c.kind != "view" and c.error is None]
        if not usable:
            reasons = "; ".join(
                f"{c.name}: {c.error}"
                if c.error
                else f"{c.name}: views are not supported yet"
                for c in matches
            )
            raise click.ClickException(
                f"nothing to generate for {_said(pattern)} ({reasons})"
            )


def _warn_empty(schema: DatabaseSchema, patterns: Sequence[Matcher]) -> None:
    for collection in schema.collections:
        if not name_matches(collection.name, patterns or None, ()):
            continue
        if (
            collection.stats is not None
            and collection.stats.sampled == 0
            and collection.error is None
        ):
            click.echo(
                f"warning: collection {collection.name!r} is empty, so its "
                "class has no fields",
                err=True,
            )


def _load_schema_for_generate(
    *,
    collections: tuple[Name, ...],
    collection_prefixes: tuple[Prefix, ...],
    excludes: tuple[Name, ...],
    exclude_prefixes: tuple[Prefix, ...],
    select_all: bool,
    schema_file: str | None,
    connection: dict[str, Any],
) -> tuple[DatabaseSchema, list[Matcher] | None, list[Matcher]]:
    if not collections and not collection_prefixes and not select_all:
        raise click.UsageError(
            "give at least one --collection or --collection-prefix, or use "
            "--all"
        )
    patterns = [] if select_all else chosen(collections, collection_prefixes)

    if schema_file is not None:
        try:
            schema = loads(read_text_file(schema_file, "the schema"))
        except IntrospectionError as error:
            raise click.ClickException(f"{schema_file}: {error}") from error
    else:
        schema = _inspect_live(
            collections=[p for p in patterns if isinstance(p, Name)],
            collection_prefixes=[p for p in patterns if isinstance(p, Prefix)],
            excludes=excludes,
            exclude_prefixes=exclude_prefixes,
            **connection,
        )
    if patterns:
        _check_matches(schema, patterns)
    _warn_empty(schema, patterns)
    return schema, patterns or None, chosen(excludes, exclude_prefixes)


@click.group(name="generate")
def generate_group() -> None:
    """Generate Beanie model code or a runnable application from a database."""


@generate_group.command(name="models")
@connection_options
@selection_options
@click.option(
    "--all",
    "select_all",
    is_flag=True,
    help="Generate every collection of the database.",
)
@click.option(
    "--schema",
    "schema_file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Generate from a schema saved by `beanie inspect` instead of "
    "connecting to a database.",
)
@click.option(
    "--models",
    "module",
    default=None,
    help="The module of the models to create or extend, for example "
    "myapp.models. Existing code is left alone.",
)
@click.option(
    "--out",
    type=click.Path(dir_okay=False),
    default=None,
    help="Write to this file instead of --models.",
)
@click.option(
    "--stdout", "to_stdout", is_flag=True, help="Print the code (default)."
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be written without writing it.",
)
@click.option(
    "--enums",
    is_flag=True,
    help="Turn fields that look like enumerations into Enum classes.",
)
def generate_models_command(
    *,
    collections: tuple[Name, ...],
    collection_prefixes: tuple[Prefix, ...],
    excludes: tuple[Name, ...],
    exclude_prefixes: tuple[Prefix, ...],
    select_all: bool,
    schema_file: str | None,
    module: str | None,
    out: str | None,
    to_stdout: bool,
    dry_run: bool,
    enums: bool,
    **connection: Any,
) -> None:
    """Generate Beanie model classes from a database's collections."""
    if sum(bool(x) for x in (module, out, to_stdout)) > 1:
        raise click.UsageError("choose one of --models, --out and --stdout")
    schema, only, exclude = _load_schema_for_generate(
        collections=collections,
        collection_prefixes=collection_prefixes,
        excludes=excludes,
        exclude_prefixes=exclude_prefixes,
        select_all=select_all,
        schema_file=schema_file,
        connection=connection,
    )

    target = Path(out) if out else None
    if module:
        target = module_path(module, Path.cwd())

    if target is None or not target.exists():
        source = codegen.generate_source(
            schema, only=only, exclude=exclude, enums=enums
        )
        summary = "created"
        changed = True
    else:
        try:
            result = codegen.merge_into_module(
                read_text_file(target, "the models file"),
                schema,
                collections=[
                    Name(name)
                    for name in _merge_selection(schema, only, exclude)
                ],
                enums=enums,
            )
        except GenerationError as error:
            raise click.ClickException(
                f"{str(error).rstrip('.')}. Nothing was changed. "
                f"{error.beanie_hint or ''}".strip()
            ) from error
        source = result.source
        changed = bool(result.added)
        summary = (
            f"added {', '.join(result.added) or 'nothing'}; already "
            f"defined, left alone: {', '.join(result.skipped) or 'none'}"
        )

    if target is None or dry_run:
        click.echo(source, nl=False)
        if target is not None:
            click.echo(f"dry run, {target} not written: {summary}", err=True)
        return
    if changed:
        make_folder(target.parent, "the folder of the models file")
        write_text_file(target, source, "the models file")
    click.echo(f"{target}: {summary}", err=True)


@generate_group.command(name="app")
@connection_options
@selection_options
@click.option(
    "--all",
    "select_all",
    is_flag=True,
    help="Generate every collection of the database.",
)
@click.option(
    "--schema",
    "schema_file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Generate from a schema saved by `beanie inspect` instead of "
    "connecting to a database.",
)
@click.option(
    "--out",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("beanie_app"),
    show_default=True,
    help="Folder to write the generated application files into.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Replace existing generated files in the --out folder.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be written without writing any files.",
)
@click.option(
    "--enums",
    is_flag=True,
    help="Turn fields that look like enumerations into Enum classes.",
)
@click.option(
    "--mcp/--no-mcp",
    "include_mcp",
    default=False,
    show_default=True,
    help="Wire a Beanie MCP session into the generated application.",
)
@click.option(
    "--auth/--no-auth",
    "include_auth",
    default=False,
    show_default=True,
    help="Wire beanie.auth (FastAPIAuth) routes and user models into the app.",
)
def generate_app_command(
    *,
    collections: tuple[Name, ...],
    collection_prefixes: tuple[Prefix, ...],
    excludes: tuple[Name, ...],
    exclude_prefixes: tuple[Prefix, ...],
    select_all: bool,
    schema_file: str | None,
    out: Path,
    force: bool,
    dry_run: bool,
    enums: bool,
    include_mcp: bool,
    include_auth: bool,
    **connection: Any,
) -> None:
    """Generate a runnable Beanie application folder (models, admin, app)."""
    schema, only, exclude = _load_schema_for_generate(
        collections=collections,
        collection_prefixes=collection_prefixes,
        excludes=excludes,
        exclude_prefixes=exclude_prefixes,
        select_all=select_all,
        schema_file=schema_file,
        connection=connection,
    )
    app_options = codegen.AppOptions(
        enums=enums,
        include_mcp=include_mcp,
        include_auth=include_auth,
    )
    try:
        generated = codegen.generate_app(
            schema, only=only, exclude=exclude, options=app_options
        )
        if dry_run:
            for generated_file in generated.files:
                click.echo(f"--- {generated_file.relative_path} ---")
                click.echo(generated_file.content, nl=False)
            click.echo(f"dry run, {out} not written", err=True)
            return
        written = codegen.write_generated_app(generated, out, force=force)
    except GenerationError as error:
        raise click.ClickException(
            f"{error}. {error.beanie_hint or ''}".strip()
        ) from error
    names = ", ".join(path.name for path in written)
    click.echo(f"{out}: wrote {names}", err=True)


def _merge_selection(
    schema: DatabaseSchema,
    only: Sequence[Matcher] | None,
    exclude: Sequence[Matcher],
) -> list[str]:
    names = []
    for collection in schema.collections:
        if name_matches(collection.name, only, exclude):
            names.append(collection.name)
    return names


def _restrict(schema: DatabaseSchema, names: Sequence[str]) -> DatabaseSchema:
    kept = tuple(c for c in schema.collections if c.name in set(names))
    return replace(schema, collections=kept)


@click.command(name="diff")
@connection_options
@selection_options
@click.option(
    "--models",
    "model_modules",
    multiple=True,
    required=True,
    help="Dotted path of a module with Beanie documents, for example "
    "myapp.models. Repeatable.",
)
@click.option(
    "--schema",
    "schema_file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Compare with a schema saved by `beanie inspect` instead of "
    "connecting to a database.",
)
@click.option(
    "--all-collections",
    is_flag=True,
    help="Also report collections that no model covers.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["text", "json"]),
    default="text",
    show_default=True,
)
@click.option(
    "--fail-on",
    type=click.Choice(["error", "warning", "info", "never"]),
    default="error",
    show_default=True,
    help="Exit with status 1 when a finding is at least this serious.",
)
@click.pass_context
def diff_command(
    context: click.Context,
    *,
    model_modules: tuple[str, ...],
    schema_file: str | None,
    all_collections: bool,
    output_format: str,
    fail_on: str,
    collections: tuple[Name, ...],
    collection_prefixes: tuple[Prefix, ...],
    excludes: tuple[Name, ...],
    exclude_prefixes: tuple[Prefix, ...],
    **connection: Any,
) -> None:
    """
    Compare Beanie models with what the data looks like.

    Documents are always read (`--ignore-validator` is implied): the point is
    to find documents the models could not load.
    """
    try:
        expected = from_models(load_models(model_modules))
    except IntrospectionError as error:
        raise click.ClickException(str(error)) from error
    names = [
        c.name
        for c in expected.collections
        if name_matches(
            c.name,
            chosen(collections, collection_prefixes) or None,
            chosen(excludes, exclude_prefixes),
        )
    ]
    if not names:
        raise click.ClickException("no model matches the selected collections")
    expected = _restrict(expected, names)

    if schema_file is not None:
        try:
            observed = loads(read_text_file(schema_file, "the schema"))
        except IntrospectionError as error:
            raise click.ClickException(f"{schema_file}: {error}") from error
        if not all_collections:
            observed = _restrict(observed, names)
    else:
        connection["ignore_validator"] = True
        observed = _inspect_live(
            collections=[] if all_collections else [Name(n) for n in names],
            collection_prefixes=[],
            excludes=excludes,
            exclude_prefixes=exclude_prefixes,
            **connection,
        )

    report = diff_schemas(expected, observed)
    click.echo(
        report.to_json() if output_format == "json" else report.to_text(),
        nl=False,
    )
    if fail_on != "never" and report.exceeds(fail_on):
        context.exit(1)

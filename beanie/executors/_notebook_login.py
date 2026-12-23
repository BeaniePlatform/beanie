"""`beanie notebook login-plan`: connect read-only to read stored
AccessRole(s) and collection names, then print the MongoDB commands that make a
read-only login for the notebook of those role(s). Never writes to MongoDB."""

from __future__ import annotations

import click

from beanie._env_names import DB_ENV_NAMES
from beanie._odm.utils.error_text import with_hint
from beanie._rights_patterns import Matcher, Name, Prefix
from beanie._sensitive import SensitivityIndex
from beanie.auth import Role
from beanie.exceptions import ContainerError
from beanie.executors._common import (
    Connection,
    connection_options,
    env_value,
    load_models_or_stop,
    names_callback,
    prefixes_callback,
    with_accounts,
)
from beanie.executors._notebook_image import image_group
from beanie.notebook._container.login_plan import (
    login_plan,
    render_json,
    render_mongosh,
)
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts


@click.group(name="notebook")
def notebook_group() -> None:
    """Tools for the notebook of the admin panel."""


notebook_group.add_command(image_group)


@notebook_group.command(name="login-plan")
@connection_options
@click.option(
    "--role",
    "role_names",
    multiple=True,
    required=True,
    metavar="NAME",
    help="Stored role name to build the notebook login plan from. Repeatable; "
    "all passed roles must hold Right.NOTEBOOK and share the same "
    "notebook_login.",
)
@click.option(
    "--models",
    "model_modules",
    multiple=True,
    help="Dotted path of a module with Beanie documents. Repeatable. Needed "
    "when a role uses non_sensitive collections.",
)
@click.option(
    "--exclude-name",
    "exclude_names",
    multiple=True,
    callback=names_callback,
    metavar="NAME",
    help="Exact collection name to exclude (always wins). Repeatable.",
)
@click.option(
    "--exclude-prefix",
    "exclude_prefixes",
    multiple=True,
    callback=prefixes_callback,
    metavar="PREFIX",
    help="Collection name prefix to exclude (always wins). Repeatable.",
)
@click.option(
    "--replace",
    is_flag=True,
    help="Drop the user and the role first if they exist, so the plan can be "
    "run again when the roles or models change.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["mongosh", "json"]),
    default="mongosh",
    show_default=True,
)
def login_plan_command(
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    database: str | None,
    connect_timeout_ms: int,
    role_names: tuple[str, ...],
    model_modules: tuple[str, ...],
    exclude_names: tuple[Name, ...],
    exclude_prefixes: tuple[Prefix, ...],
    replace: bool,
    output_format: str,
) -> None:
    """Print the commands that make a login for the notebook of one or more
    stored roles: it reads the allowed collections of one database and nothing
    else. Connects read-only to read the roles and collection names, and never
    writes to MongoDB. Apply the printed plan with mongosh as a user who may
    create roles and users."""
    models = load_models_or_stop(model_modules)
    non_sensitive = (
        SensitivityIndex.of(models).non_sensitive() if models else frozenset()
    )
    connection = Connection(
        uri,
        uri_env,
        uri_file,
        database or env_value(DB_ENV_NAMES),
        connect_timeout_ms,
        SERVICE_COLLECTION,
    )

    async def run(accounts: Accounts) -> None:
        roles: list[Role] = [
            await accounts.get_role(name) for name in role_names
        ]
        db_collections = await accounts.database.list_collection_names()
        exclude: tuple[Matcher, ...] = (*exclude_names, *exclude_prefixes)
        try:
            steps = login_plan(
                accounts.database.name,
                roles,
                db_collections,
                non_sensitive=non_sensitive,
                service_collection=connection.collection,
                exclude=exclude,
                replace=replace,
            )
        except ContainerError as error:
            raise click.ClickException(with_hint(error)) from None
        click.echo(
            render_json(steps)
            if output_format == "json"
            else render_mongosh(steps),
            nl=False,
        )

    with_accounts(connection, run, write=False)

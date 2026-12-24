"""The `role`, `user` and `token` command groups, shared by `beanie mcp` and `beanie admin`."""

from __future__ import annotations

import datetime as dt

import click

from beanie._modes import Mode
from beanie._odm.utils.error_text import with_hint
from beanie._rights import DATA_RIGHTS, Right
from beanie._rights_patterns import (
    Matcher,
    Name,
    Prefix,
    unmatched_matcher_warnings,
)
from beanie._sensitive import _collection_of
from beanie.auth import ADMINISTRATOR, TokenLimit
from beanie.database import Database
from beanie.exceptions import AccessError
from beanie.executors._common import (
    MODE_WORDS,
    Connection,
    load_models_or_stop,
    names_callback,
    prefixes_callback,
    with_accounts,
)
from beanie.notebook._right import LABEL, WARNING
from beanie.platform.access import _account_log as account_log
from beanie.platform.access._accounts import (
    DEFAULT_TOKEN_EXPIRY,
    ROLE_NAMES_HINT,
    Accounts,
    Token,
    parse_expiry,
    role_names,
)
from beanie.platform.access._journal import Journal
from beanie.platform.access._presets import PRESETS, presets_of
from beanie.platform.access._presets import preset as find_preset
from beanie.platform.access._role import (
    COLLECTIONS_CHOICES,
    AccessRole,
    Collections,
    parse_collections,
)
from beanie.platform.access._sensitive_warning import role_grant_warnings

_MODES = click.Choice(MODE_WORDS)
_COLLECTIONS = click.Choice(COLLECTIONS_CHOICES)
_MODE_BY_VALUE = {m.value: m for m in Mode}
_RIGHT_BY_VALUE = {r.value: r for r in Right}
_DATA_BY_VALUE = {r.value: r for r in DATA_RIGHTS}


def _rights_callback(
    context: click.Context,
    parameter: click.Parameter,
    texts: tuple[str, ...],
) -> frozenset[Right]:
    """Validate repeatable `--right` values as exact `Right` enum values."""
    known = ", ".join(r.value for r in Right)
    found: set[Right] = set()
    for text in texts:
        right = _RIGHT_BY_VALUE.get(text)
        if right is None:
            hint = (
                f"Collections go in --collections selected --select-name NAME "
                f"or --select-prefix PREFIX; --right takes one exact right "
                f"name ({known})."
                if ":" in text and not text.startswith("$")
                else f"Use one exact right name: {known}."
            )
            raise click.BadParameter(
                f"{text!r} is not a right name. {hint}",
                ctx=context,
                param=parameter,
            )
        found.add(right)
    return frozenset(found)


def _scopes_callback(
    context: click.Context,
    parameter: click.Parameter,
    texts: tuple[str, ...],
) -> tuple[Mode | None, tuple[Right, ...]]:
    """Validate repeatable `--scope` values: at most one `Mode` plus data `Right`s."""
    modes_text = ", ".join(m.value for m in Mode)
    rights_text = ", ".join(r.value for r in DATA_RIGHTS)
    mode: Mode | None = None
    rights: list[Right] = []
    for text in texts:
        if text in _MODE_BY_VALUE:
            if mode is not None:
                raise click.BadParameter(
                    f"give at most one mode in --scope ({modes_text}); "
                    f"got {mode.value!r} and {text!r}",
                    ctx=context,
                    param=parameter,
                )
            mode = _MODE_BY_VALUE[text]
            continue
        right = _DATA_BY_VALUE.get(text)
        if right is not None:
            rights.append(right)
            continue
        raise click.BadParameter(
            f"{text!r} is not a token scope. A token only narrows modes "
            f"({modes_text}) and data rights ({rights_text}).",
            ctx=context,
            param=parameter,
        )
    return mode, tuple(rights)


# ---------------------------------------------------------------- the roles


@click.group("role")
def role_group() -> None:
    """Roles: what a person may do and see at most."""


@role_group.command("create")
@click.argument("name")
@click.option(
    "--mode",
    type=_MODES,
    help="The ceiling of the role on its collections. Without --right the "
    "role holds the data rights of that mode and the assistant.",
)
@click.option(
    "--preset",
    help="Start from a preset: " + ", ".join(p.name for p in PRESETS) + ".",
)
@click.option(
    "--collections",
    "collections",
    type=_COLLECTIONS,
    multiple=True,
    help="How the role chooses its collections, once for the whole role: "
    "all, non-sensitive (every collection whose models hold no Sensitive "
    "field), or selected (named with --select-name / --select-prefix).",
)
@click.option(
    "--select-name",
    "select_names",
    multiple=True,
    callback=names_callback,
    help="Exact collection name to include (with --collections selected or "
    "--preset guest). Repeatable.",
)
@click.option(
    "--select-prefix",
    "select_prefixes",
    multiple=True,
    callback=prefixes_callback,
    help="Collection name prefix to include (with --collections selected or "
    "--preset guest). Repeatable.",
)
@click.option(
    "--exclude-name",
    "exclude_names",
    multiple=True,
    callback=names_callback,
    help="Exact collection name to exclude (always wins). Repeatable.",
)
@click.option(
    "--exclude-prefix",
    "exclude_prefixes",
    multiple=True,
    callback=prefixes_callback,
    help="Collection name prefix to exclude (always wins). Repeatable.",
)
@click.option(
    "--right",
    "named",
    multiple=True,
    callback=_rights_callback,
    help="A right the role holds besides those of its mode or preset, by "
    "its exact name, for example $admin:approve or $tools:notebook-direct. "
    "Repeat for more.",
)
@click.option(
    "--notebook-login",
    "notebook_login",
    help="The name of the login of the database that the notebook of this "
    "role uses (a name the operator gave the runner; see `beanie notebook "
    "login-plan`). Required with --right $tools:notebook-direct.",
)
@click.option(
    "--for-tokens",
    "for_tokens",
    is_flag=True,
    help="Mark this role as a pattern for tokens. It changes nothing for the "
    "people who hold the role. Replacing the role WITHOUT this flag "
    "takes the mark away.",
)
@click.option(
    "--replace",
    "replace",
    is_flag=True,
    help="Change a role that exists already. Without it a taken name is "
    "refused.",
)
@click.option(
    "--models",
    "model_modules",
    multiple=True,
    help="Dotted path of a module with Beanie documents. Repeatable. With it "
    "the command warns when the role reads a collection that has Sensitive "
    "fields.",
)
@click.pass_obj
def role_create(
    connection: Connection,
    name: str,
    mode: str | None,
    preset: str | None,
    collections: tuple[str, ...],
    select_names: tuple[Name, ...],
    select_prefixes: tuple[Prefix, ...],
    exclude_names: tuple[Name, ...],
    exclude_prefixes: tuple[Prefix, ...],
    named: frozenset[Right],
    notebook_login: str | None,
    for_tokens: bool,
    replace: bool,
    model_modules: tuple[str, ...],
) -> None:
    """Create a role; with --replace, change one you created before."""
    if len(collections) > 1:
        raise click.UsageError(
            "--collections takes one value for the whole role, not several "
            f"({', '.join(collections)}): all, non-sensitive or selected."
        )
    if bool(mode) == bool(preset):
        raise click.UsageError("Give one of --mode or --preset, not both.")
    try:
        preset_item = find_preset(preset) if preset else None
    except AccessError as error:
        raise click.UsageError(with_hint(error)) from error
    if collections:
        chosen = parse_collections(collections[0])
    elif preset_item is not None and preset_item.needs_collections:
        chosen = Collections.SELECTED
    else:
        chosen = Collections.ALL
    select: tuple[Matcher, ...] = (*select_names, *select_prefixes)
    exclude: tuple[Matcher, ...] = (*exclude_names, *exclude_prefixes)
    if chosen is Collections.SELECTED and not select:
        raise click.UsageError(
            "--collections selected needs at least one collection: give "
            "--select-name NAME or --select-prefix PREFIX."
        )
    if chosen is not Collections.SELECTED and select:
        raise click.UsageError(
            "--select-name and --select-prefix go with --collections selected, "
            f"not --collections {chosen.value.replace('_', '-')}."
        )
    has_notebook = Right.NOTEBOOK in named or (
        preset_item is not None and Right.NOTEBOOK in preset_item.rights
    )
    if notebook_login is not None and not has_notebook:
        raise click.UsageError(
            f"--notebook-login goes with --right {Right.NOTEBOOK.value}: a "
            "login is for a role that holds the right to the direct notebook."
        )
    if has_notebook and not (notebook_login or "").strip():
        raise click.UsageError(
            "--notebook-login is required when granting the direct notebook "
            f"right (--right {Right.NOTEBOOK.value})."
        )

    warnings: list[str] = []
    # the modules are loaded before anything is saved: a bad path stops the
    # command with nothing stored
    models = load_models_or_stop(model_modules)

    async def save(accounts: Accounts) -> None:
        log = operator_log(accounts)
        known = [r for r in await accounts.roles() if r.name == name]
        had = account_log.roles_hold_notebook(known)
        before = next((r for r in known if isinstance(r, AccessRole)), None)
        if preset_item is not None:
            role = AccessRole(
                name=name,
                mode=preset_item.mode,
                collections=chosen,
                select=select,
                exclude=exclude,
                rights=preset_item.rights | named,
                for_tokens=for_tokens,
                notebook_login=notebook_login,
            )
        else:
            parsed_mode = Mode.parse(mode or "")
            held = frozenset({*parsed_mode.rights, Right.ASSISTANT})
            role = AccessRole(
                name=name,
                mode=parsed_mode,
                collections=chosen,
                select=select,
                exclude=exclude,
                rights=held | named,
                for_tokens=for_tokens,
                notebook_login=notebook_login,
            )

        replace_hint = "Add --replace to change it."
        await accounts.check_role_write(
            role, replace=replace, replace_hint=replace_hint
        )

        async def make() -> None:
            await account_log.logged_together(
                log,
                account_log.role_entries(before, role),
                lambda: accounts.create_role(
                    role, replace=replace, replace_hint=replace_hint
                ),
            )

        await account_log.with_notebook_right(
            log,
            had=had,
            gets=has_notebook,
            kind="role",
            target=name,
            change=make,
        )
        if models:
            warnings.extend(role_grant_warnings(models, role))
        matchers = (*select, *exclude)
        if matchers:
            known_names = set(await Database(accounts.database).collections())
            known_names.update(_collection_of(m) for m in models)
            warnings.extend(unmatched_matcher_warnings(matchers, known_names))

    if has_notebook:
        click.echo(LABEL)
        click.echo(WARNING)
        click.echo("")
    with_accounts(connection, save)
    click.echo(f"Role {name} saved.")
    for text in warnings:
        click.echo(f"Warning: {text}")


def operator_log(accounts: Accounts) -> account_log.Logger:
    """The edit log of the service collection, for a command: no person asks,
    so an entry has no user and its detail says `by: command line`."""
    return account_log.operator_logger(
        Journal(accounts.database, accounts.collection_name)
    )


@role_group.command("list")
@click.pass_obj
def role_list(connection: Connection) -> None:
    """Show the roles."""
    roles = with_accounts(connection, lambda accounts: accounts.roles(), False)
    for role in roles or []:
        if not isinstance(role, AccessRole):
            kind = "built-in" if role is ADMINISTRATOR else "custom"
            click.echo(f"{role.name:<16} {Mode.FULL.value:<10} {kind:<9} ")
            continue
        extras = []
        if Right.NOTEBOOK in role.rights:
            extras.append("direct notebook")
        if role.notebook_login:
            extras.append("notebook login " + role.notebook_login)
        if role.collections is not Collections.ALL:
            extras.append("collections " + role.collections.value)
        for matcher in role.select:
            extras.append(f"select {matcher}")
        for matcher in role.exclude:
            extras.append(f"except {matcher}")
        found = presets_of(role)
        extras.append("preset " + ", ".join(found) if found else "custom")
        click.echo(
            f"{role.name:<16} {role.mode.value:<10} {'custom':<9} "
            + "; ".join(extras)
        )


@role_group.command("delete")
@click.argument("name")
@click.pass_obj
def role_delete(connection: Connection, name: str) -> None:
    """Delete a role nobody uses."""

    async def delete(accounts: Accounts) -> None:
        log = operator_log(accounts)
        held = account_log.roles_hold_notebook(
            r for r in await accounts.roles() if r.name == name
        )

        async def remove() -> None:
            await log(
                *account_log.role_deleted(name),
                lambda: accounts.delete_role(name),
            )

        await account_log.with_notebook_right(
            log,
            had=held,
            gets=False,
            kind="role",
            target=name,
            change=remove,
        )

    with_accounts(connection, delete)
    click.echo(f"Deleted role {name}.")


def product_of(context: click.Context) -> str:
    """`beanie admin` or `beanie mcp`: the product that runs this command."""
    group = context.parent  # user, role or token
    product = group.parent if group else None
    return product.command_path if product else "beanie mcp"


# ---------------------------------------------------------------- the users


def roles_given(
    context: click.Context, parameter: click.Parameter, roles: tuple[str, ...]
) -> list[str]:
    """The click callback of the roles of a person, run while the command
    line is read, so a bad list fails before a connection is opened."""
    try:
        return list(role_names(roles))
    except AccessError as error:
        message = (
            f"{error.message}. Give a role name, for example --role support."
            if error.beanie_hint == ROLE_NAMES_HINT
            else with_hint(error)
        )
        raise click.BadParameter(
            message, ctx=context, param=parameter
        ) from error


@click.group("user")
def user_group() -> None:
    """Users: a person with a role."""


@user_group.command("create")
@click.argument("name")
@click.option(
    "--role",
    "roles",
    multiple=True,
    callback=roles_given,
    required=True,
    help="A role of the person. Repeat it to give several.",
)
@click.option(
    "--password",
    "ask_password",
    is_flag=True,
    help="Ask for a password too (used to log in to the admin panel).",
)
@click.pass_obj
def user_create(
    connection: Connection,
    name: str,
    roles: list[str],
    ask_password: bool,
) -> None:
    """Create a user."""
    password = (
        click.prompt("Password", hide_input=True, confirmation_prompt=True)
        if ask_password
        else None
    )

    async def create(accounts: Accounts) -> None:
        log = operator_log(accounts)
        known = await accounts.roles_by_name()

        async def add() -> None:
            await log(
                *account_log.user_added(name, roles),
                lambda: accounts.create_user(name, roles, password=password),
            )

        await account_log.with_notebook_right(
            log,
            had=False,
            gets=account_log.named_roles_hold_notebook(roles, known),
            kind="user",
            target=name,
            change=add,
        )

    with_accounts(connection, create)
    click.echo(
        f"Created user {name} with the roles {', '.join(roles)}. Next: "
        f"`{product_of(click.get_current_context())} token create {name} "
        "--name CLIENT` gives them a token."
    )


@user_group.command("list")
@click.pass_obj
def user_list(connection: Connection) -> None:
    """Show the users."""
    users = with_accounts(connection, lambda accounts: accounts.users(), False)
    if not users:
        product = product_of(click.get_current_context())
        click.echo(
            f"No users. Create a role first, then a user with "
            f"`{product} user create NAME --role ROLE`."
        )
        return
    for user in users:
        login = "password" if user.password_hash else "no password"
        click.echo(f"{user.name:<20} {', '.join(user.roles):<16} {login}")


@user_group.command("role")
@click.argument("name")
@click.argument("roles", nargs=-1, required=True, callback=roles_given)
@click.pass_obj
def user_role(connection: Connection, name: str, roles: list[str]) -> None:
    """Replace the roles of a user with the list (tokens follow at once)."""

    async def change(accounts: Accounts) -> None:
        log = operator_log(accounts)
        target = await accounts.get_user(name)
        known = await accounts.roles_by_name()
        await accounts._need_stored(roles, known)

        await account_log.logged_with_notebook_right(
            log,
            account_log.user_roles(name, target.roles, roles),
            had=account_log.named_roles_hold_notebook(target.roles, known),
            gets=account_log.named_roles_hold_notebook(roles, known),
            kind="user",
            target=name,
            check=lambda: accounts.keep_an_administrator(name, roles),
            change=lambda: accounts.set_roles_keeping_an_administrator(
                name, roles, known
            ),
        )

    with_accounts(connection, change)
    click.echo(f"{name} now has the roles {', '.join(roles)}.")


@user_group.command("password")
@click.argument("name")
@click.pass_obj
def user_password(connection: Connection, name: str) -> None:
    """Set or change a user's password."""
    password = click.prompt(
        "New password", hide_input=True, confirmation_prompt=True
    )
    with_accounts(
        connection,
        lambda accounts: operator_log(accounts)(
            *account_log.user_password(name),
            lambda: accounts.set_password(name, password),
        ),
    )
    click.echo(f"Password of {name} changed.")


@user_group.command("delete")
@click.argument("name")
@click.pass_obj
def user_delete(connection: Connection, name: str) -> None:
    """Delete a user and all their tokens."""

    async def delete(accounts: Accounts) -> None:
        log = operator_log(accounts)
        target = await accounts.get_user(name)
        known = await accounts.roles_by_name()

        await account_log.logged_with_notebook_right(
            log,
            account_log.user_deleted(name, target.roles),
            had=account_log.named_roles_hold_notebook(target.roles, known),
            gets=False,
            kind="user",
            target=name,
            check=lambda: accounts.keep_an_administrator(name, None),
            change=lambda: accounts.delete_user_keeping_an_administrator(name),
        )

    with_accounts(connection, delete)
    click.echo(f"Deleted {name} and their tokens.")


# --------------------------------------------------------------- the tokens


@click.group("token")
def token_group() -> None:
    """Tokens: one per client of a user (a laptop, a script)."""


def describe_limit(limit: TokenLimit | None) -> str:
    """What a token holds, in words, for a list."""
    if limit is None:
        return "Same as its person"
    words = [limit.mode.value, *sorted(r.value for r in limit.rights)]
    if limit.collections is not None:
        words.append(
            "on "
            + ", ".join(
                m.name if isinstance(m, Name) else m.prefix + "..."
                for m in limit.collections
            )
        )
    return " ".join(words)


@token_group.command("create")
@click.argument("user")
@click.option("--name", required=True, help="The client, such as laptop.")
@click.option(
    "--scope",
    "scopes",
    multiple=True,
    callback=_scopes_callback,
    help="Narrow the token to a mode (read-only, no-delete, full; at most one) "
    "or a data right (read, aggregate, export, history, insert, update, "
    "delete). Repeat for more. Without --scope "
    "and collection options the token holds the user's data rights only "
    "(a token is never an administrator).",
)
@click.option(
    "--select-name",
    "select_names",
    multiple=True,
    callback=names_callback,
    help="Narrow the token to an exact collection name. Repeatable.",
)
@click.option(
    "--select-prefix",
    "select_prefixes",
    multiple=True,
    callback=prefixes_callback,
    help="Narrow the token to collections starting with this prefix. "
    "Repeatable.",
)
@click.option(
    "--expires",
    default=DEFAULT_TOKEN_EXPIRY,
    help="When the token stops working: 90d, 12w, 1y, never or a date such as "
    f"2027-01-31. Defaults to {DEFAULT_TOKEN_EXPIRY}.",
)
@click.pass_obj
def token_create(
    connection: Connection,
    user: str,
    name: str,
    scopes: tuple[Mode | None, tuple[Right, ...]],
    select_names: tuple[Name, ...],
    select_prefixes: tuple[Prefix, ...],
    expires: str,
) -> None:
    """Create a token for a client of a user. It is shown once."""
    mode, rights = scopes
    collections: tuple[Matcher, ...] = (*select_names, *select_prefixes)

    async def make(
        accounts: Accounts,
    ) -> tuple[str, dt.date | None, str, list[str]]:
        until = parse_expiry(expires, dt.datetime.now(dt.UTC).date())
        result_box: list[tuple[str, Token]] = []

        async def create() -> None:
            result_box.append(
                await accounts.create_token(
                    user,
                    name,
                    mode=mode,
                    rights=rights or None,
                    collections=collections or None,
                    expires=until,
                )
            )

        await operator_log(accounts)(
            *account_log.token_created(user, name), create
        )
        secret, made_token = result_box[0]
        token_warnings: list[str] = []
        if collections:
            known_names = set(await Database(accounts.database).collections())
            token_warnings = unmatched_matcher_warnings(
                collections, known_names
            )
        return (
            secret,
            until,
            describe_limit(made_token.limit),
            token_warnings,
        )

    made = with_accounts(connection, make)
    if made is None:
        return
    secret, until, held, token_warnings = made
    click.echo(
        f"Token for {user} / {name} ({held}). It is shown only now and "
        "cannot be read again:"
    )
    click.echo("")
    click.echo(f"  {secret}")
    click.echo("")
    if until:
        click.echo(f"It works until the end of {until.isoformat()}.")
    click.echo(
        "Clients send it as the header `Authorization: Bearer <token>`."
    )
    for text in token_warnings:
        click.echo(f"Warning: {text}")


@token_group.command("list")
@click.argument("user")
@click.pass_obj
def token_list(connection: Connection, user: str) -> None:
    """Show the tokens of a user (never the tokens themselves)."""
    tokens = with_accounts(
        connection, lambda accounts: accounts.tokens(user), False
    )
    if not tokens:
        click.echo(f"{user} has no tokens.")
        return
    for token in tokens:
        if token.expires is None:
            when = "never expires"
        else:
            when = f"until {token.expires.isoformat()}"
        used = (
            f"last used {token.last_used:%Y-%m-%d %H:%M}"
            if token.last_used
            else "never used"
        )
        held = describe_limit(token.limit)
        click.echo(f"{token.name:<20} {held:<30} {when:<22} {used}")


@token_group.command("revoke")
@click.argument("user")
@click.argument("name")
@click.pass_obj
def token_revoke(connection: Connection, user: str, name: str) -> None:
    """Revoke a token. It stops working within a few seconds."""
    with_accounts(
        connection,
        lambda accounts: operator_log(accounts)(
            *account_log.token_revoked(user, name),
            lambda: accounts.revoke_token(user, name),
        ),
    )
    click.echo(f"Revoked the token {name} of {user}.")

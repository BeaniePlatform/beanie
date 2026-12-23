"""The set-up of the notebooks of the panel.

The notebook mode, the check of the notebook right, the runner list, the
container set-up, the output policy, the store and the extras that
`create_admin_app` calls. Moved from `_app` as it was; `_app` imports the
names back. The state and the config are only named here (types), so this
module does not import `_app`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pymongo.errors import PyMongoError

from beanie._encryption._keys import encode_root_key
from beanie._encryption._rows import registered_keys
from beanie._env_names import EnvName
from beanie._modes import NotebookMode, RunMode
from beanie._optional import install_command, missing
from beanie._rights import Right
from beanie._sensitive import SensitivityIndex
from beanie.exceptions import (
    AccessError,
    AdminSettingsError,
    MissingDependencyError,
    NotebookError,
    NotFoundError,
)
from beanie.platform.access._role import effective
from beanie.platform.admin._features import (
    EXPLAIN_ASSISTANT,
    EXPLAIN_NOTEBOOK,
)
from beanie.platform.admin._notebook_models import (
    check_image_name,
    describe_for_image,
    notebook_models,
)
from beanie.platform.admin._notebook_outputs import OutputPolicy
from beanie.platform.admin._notebook_store import (
    CollectionStore,
    FileStore,
    NotebookStore,
)
from beanie.platform.admin._notebooks import Notebooks, notebook_modules

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminConfig, AdminState

log = logging.getLogger("beanie.platform.admin")


ASSISTANT_NEEDS_PACKAGE = (
    f"The assistant needs its package: {install_command('admin-chat')}."
)


def assistant_installer() -> Callable[..., None] | None:
    """The routes of the assistant, if its package (an extra) is installed."""
    try:
        from beanie.platform.admin._assistant_pages import (
            add_assistant_routes,
        )
    except ImportError:  # pydantic-ai, the extra admin-chat
        return None
    return add_assistant_routes


MIN_TOKEN = 24


def notebook_mode(config: AdminConfig, run: RunMode) -> NotebookMode:
    """The notebook mode of this panel: off, local or container."""
    if config.notebook is not None:
        return config.notebook
    return NotebookMode.LOCAL if run is RunMode.LOCAL else NotebookMode.OFF


def notebook_right_check(state: AdminState, run: RunMode) -> Any:
    """The live check of the right to the direct notebook for a person.

    In the local run mode the owner always holds it. In the server mode it
    reads the role of the person NOW (never a cached
    answer). In the embedded mode the host answers per request, and the panel
    writes the answer into the session of the person in the service
    collection, so every process reads the same one. A person it cannot read
    holds nothing: the check fails closed."""

    async def allowed(owner: str | None) -> bool:
        if run is RunMode.LOCAL:
            return True  # one owner on this machine, no accounts (182)
        if owner is None:
            return False
        if run is RunMode.EMBEDDED:
            return await (await state.panel_sessions()).notebook_held(owner)
        try:
            accounts = await state.accounts()
            roles = await accounts.roles_of(owner)
        except (AccessError, NotFoundError, PyMongoError):
            return False
        return effective(roles).holds(Right.NOTEBOOK)

    return allowed


async def _log_direct_holders(state: AdminState) -> None:
    """When the direct notebook is turned on, say who holds the right to it
    (names and counts), so the operator sees who can read everything."""
    try:
        accounts = await state.accounts()
        roles = [
            r.name
            for r in await accounts.roles()
            if effective([r]).holds(Right.NOTEBOOK)
        ]
        users = await accounts.users()
    except (AccessError, PyMongoError, ValueError) as error:
        log.warning(
            "the direct notebook is on; who holds the right to it could "
            "not be read: %s",
            error,
        )
        return
    holders = sorted(u.name for u in users if set(u.roles).intersection(roles))
    log.warning(
        "the direct notebook is on. Roles that hold the right to it "
        "(reads everything the notebook login can read): %s. People: %d "
        "(%s)",
        ", ".join(roles) or "none",
        len(holders),
        ", ".join(holders) or "none",
    )


def _runner_list(config: AdminConfig) -> list[tuple[str, str]]:
    """The addresses of the runners with the token of each, checked."""
    if config.notebook_runner and config.notebook_runners:
        raise AdminSettingsError(
            "give notebook_runner or notebook_runners, not both: "
            "notebook_runner is a list of one",
            hint="Keep notebook_runners with every address and remove "
            "notebook_runner.",
        )
    addresses = list(
        config.notebook_runners
        or ((config.notebook_runner,) if config.notebook_runner else ())
    )
    if not addresses:
        raise AdminSettingsError(
            "the container notebook needs notebook_runner, "
            "notebook_runner_token and notebook_gateway_token. Start the "
            "runner with `beanie notebook-runner` and give the panel its "
            "address and the two tokens (see 'Notebook modes and security').",
            hint="Start the runner with `beanie notebook-runner` and give the panel its address and the two tokens.",
        )
    if len(set(addresses)) != len(addresses):
        raise AdminSettingsError(
            "notebook_runners names an address twice",
            hint="List each runner once.",
        )
    tokens = list(config.notebook_runner_tokens)
    if tokens and len(tokens) != len(addresses):
        raise AdminSettingsError(
            "notebook_runner_tokens must have one token for each address of "
            f"notebook_runners ({len(addresses)}), it has {len(tokens)}",
            hint="Give one token for each runner in the same order, or "
            "only notebook_runner_token for all of them.",
        )
    if not tokens:
        shared = config.notebook_runner_token or ""
        tokens = [shared] * len(addresses)
    return list(zip(addresses, tokens, strict=True))


def _set_up_container(state: AdminState, config: AdminConfig) -> None:
    runners = _runner_list(config)
    gateway_token = config.notebook_gateway_token
    if not gateway_token or not all(token for _, token in runners):
        raise AdminSettingsError(
            "the container notebook needs notebook_runner, "
            "notebook_runner_token and notebook_gateway_token. Start the "
            "runner with `beanie notebook-runner` and give the panel its "
            "address and the two tokens (see 'Notebook modes and security').",
            hint="Start the runner with `beanie notebook-runner` and give the panel its address and the two tokens.",
        )
    for name, token in [
        ("notebook_runner_token", token) for _, token in runners
    ] + [("notebook_gateway_token", gateway_token)]:
        if len(token) < MIN_TOKEN:
            raise AdminSettingsError(
                f"{name} is too short: use at least {MIN_TOKEN} characters, "
                'for example `python -c "import secrets; '
                'print(secrets.token_urlsafe(32))"`',
                hint="Make a longer token, for example with secrets.token_urlsafe(32).",
            )
    if any(token == gateway_token for _, token in runners):
        raise AdminSettingsError(
            "notebook_runner_token and notebook_gateway_token must differ: "
            "one opens the runner, the other opens the panel to the runner",
            hint="Generate two different tokens, one for the runner and one for the panel.",
        )
    try:  # the container mode needs the kernel package (beanie[notebook])
        from beanie.notebook._container import http as container_http
        from beanie.notebook._container.pool import RunnerPool
        from beanie.platform.admin._notebook_container import (
            ContainerNotebooks,
            NotebookGateway,
            parse_gateway,
        )
        from beanie.platform.admin._notebook_rights import (
            login_name_for,
            rights_profile_for,
        )
    except ImportError as error:
        problem = (
            missing(error, extra="notebook")
            if isinstance(error, ModuleNotFoundError)
            else error
        )
        if isinstance(problem, MissingDependencyError):
            raise AdminSettingsError(
                "the container notebook needs its package",
                hint=problem.beanie_hint,
            ) from error
        raise AdminSettingsError(
            f"the container notebook cannot be imported: {problem}",
            hint=f"Reinstall it: {install_command('notebook')}.",
        ) from error
    parse_gateway(
        config.notebook_gateway
    )  # refuses an address that is not local
    check_image_name(config.notebook_image)
    models_text: str | None = None
    if config.notebook_image not in (None, "default"):
        # an own image holds the real classes: it gets the description to
        # COMPARE with its own, custom fields included (recorded by name)
        models_text = describe_for_image(notebook_models(state))
    elif notebook_models(state):
        # the default image has no code of the application, and no classes
        # are rebuilt from a description: with registered models the only
        # way is an own image
        raise AdminSettingsError(
            "Notebook: this image has no app models; build your own image "
            "from the base. The default notebook image has no "
            "code of your application, so it cannot show the models "
            "registered in the panel",
            hint="Set notebook_image to an image built from the Beanie "
            "notebook base image with your application code, or turn the "
            "notebook off (see docs/batteries/admin-notebook-image.md).",
        )
    gateway = NotebookGateway(
        state, gateway_token, limits=config.notebook_limits
    )
    pool = RunnerPool(
        {
            address: container_http.RunnerClient(
                address, token, timeout=config.notebook_timeout + 120
            )
            for address, token in runners
        }
    )
    state.notebook_gateway = gateway
    state.notebooks = ContainerNotebooks(
        pool,
        gateway,
        timeout=config.notebook_timeout,
        allowed=notebook_right_check(state, config.run),
        models_text=models_text,
        image=config.notebook_image or "default",
        limits=config.notebook_limits,
        rights=rights_profile_for(state, config.run),
        login=login_name_for(state, config.run),
        store=_notebook_store(state, config),
        policy=_output_policy(state, config),
        retention_days=config.output_retention_days,
    )


def _output_policy(state: AdminState, config: AdminConfig) -> OutputPolicy:
    """What is stored of a result: not the result of a cell that read a
    collection that holds sensitive data or that no model describes."""

    def sensitive(name: str) -> bool:
        index = SensitivityIndex.of(notebook_models(state))
        return index.holds_sensitive(name)

    return OutputPolicy(
        sensitive=sensitive, store_sensitive=config.store_sensitive_outputs
    )


def _check_notebook_folder(config: AdminConfig, run: RunMode) -> None:
    if run is not RunMode.LOCAL and config.notebook_folder:
        raise AdminSettingsError(
            f"notebook_folder is only for the local run mode, not for the {run} mode",
            hint="In server or embedded mode notebooks are stored in MongoDB, "
            "not a local folder; remove notebook_folder.",
        )


def _notebook_store(state: AdminState, config: AdminConfig) -> NotebookStore:
    """Where the notebooks are kept: files in the local run mode (they open in
    Jupyter and VS Code), cards of the service database in the shared modes."""
    _check_notebook_folder(config, config.run)
    if config.run is RunMode.LOCAL:
        folder = (
            Path(config.notebook_folder)
            if config.notebook_folder
            else Path.home() / ".beanie" / "notebooks"
        )
        return FileStore(folder, config.notebook_limits)

    async def cards() -> Any:
        if await state.ensure(None) is None or state.database is None:
            raise NotebookError(
                "the database of the panel cannot be reached, so the "
                "notebooks cannot be read or saved",
                "database",
                hint="Check the connection of the panel, then try again.",
            )
        return state.database[f"{config.service_collection}_notebooks"]

    return CollectionStore(cards, config.notebook_limits)


def _encryption_key_for(state: AdminState) -> str | None:
    """Resolve the base64 encryption root key from initialized models or `BEANIE_KEYS`."""
    for model in notebook_models(state):
        found = registered_keys(model)
        if found is not None:
            return encode_root_key(found)
    return os.environ.get(EnvName.KEYS, "").strip() or None


async def _skip_local_login_check(_uri: str) -> str | None:
    """Local mode without an explicit notebook_uri uses the panel's own local
    MongoDB connection directly, without requiring a separate read-only login."""
    await asyncio.sleep(0)
    return None


def _set_up_extras(
    state: AdminState, config: AdminConfig, uri: str | None, run: RunMode
) -> Callable[..., None] | None:
    """The notebook and the assistant: each is on or off for this mode."""
    _check_notebook_folder(config, run)
    mode = notebook_mode(config, run)
    state.notebook_mode = mode
    state.notebook_limits = config.notebook_limits
    wanted = mode is NotebookMode.LOCAL
    if mode is NotebookMode.CONTAINER:
        _set_up_container(state, config)
    elif wanted and run is not RunMode.LOCAL:
        # the local kind runs the code of a cell as the user of the panel,
        # with no isolation: it is for one owner on this machine, never for
        # a person who signed in to a shared panel
        raise AdminSettingsError(
            "notebook = local runs the code of a cell as the user of the "
            f"panel, so it is only for the local run mode, not for the "
            f"{run} mode. In a shared mode use notebook = container "
            "(see 'Notebook modes and security')",
            hint='Use notebook = "container" in this mode, or run the panel in the local mode.',
        )
    elif not wanted:
        state.notebook_off = f"The notebook is off. {EXPLAIN_NOTEBOOK[run]}"
    if wanted:
        # the local notebook is for one owner on this machine: it reads with
        # `notebook_uri` when that is set, else with the connection of the
        # panel
        login = config.notebook_uri or uri
        if login:
            state.notebooks = Notebooks(
                login,
                state.database_name,
                notebook_modules(state.models),
                timeout=config.notebook_timeout,
                limits=config.notebook_limits,
                store=_notebook_store(state, config),
                policy=_output_policy(state, config),
                retention_days=config.output_retention_days,
                login_check=(
                    None if config.notebook_uri else _skip_local_login_check
                ),
                keys_provider=lambda: _encryption_key_for(state),
            )
        else:
            state.notebook_off = (
                "The notebook needs a database connection: start the panel "
                "with --connection-string, or set notebook_uri."
            )
    install_assistant = assistant_installer()
    asked = (
        run is RunMode.LOCAL if config.assistant is None else config.assistant
    )
    if not asked:
        state.assistant_off = f"The assistant is off. {EXPLAIN_ASSISTANT[run]}"
    elif install_assistant is None:
        state.assistant_off = ASSISTANT_NEEDS_PACKAGE
    return install_assistant

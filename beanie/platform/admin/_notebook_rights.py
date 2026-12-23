"""
The rights of a person in a container notebook.

The panel builds a `RightsProfile` from the role of the person AT THE START of
the notebook and sends it with the start; the container reads only what the
role may read. The role is read now, never from a cache. A profile that cannot
be built stops the start: a notebook must not run unfenced. A changed role
takes effect at the next start of the notebook.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pymongo.errors import PyMongoError

from beanie._modes import RunMode
from beanie._rights import Right
from beanie._sensitive import SensitivityIndex
from beanie.auth import Role
from beanie.exceptions import (
    AccessError,
    AuthError,
    NotebookError,
    NotFoundError,
)
from beanie.notebook._guard import MAX_ENTRIES, RightsProfile
from beanie.platform.access._principal import Principal
from beanie.platform.access._role import AccessRole
from beanie.platform.admin._notebook_models import notebook_models

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

RightsProducer = Callable[[str | None], Awaitable[str]]

_PATTERN_CHARACTERS = frozenset("*?[]")


def _unreadable(why: str, kind: str = "rights") -> NotebookError:
    subject = "rights" if kind == "rights" else "login"
    return NotebookError(
        f"the {subject} of your role could not be read: {why}",
        kind,
        hint="Try again in a moment; if it stays, ask an administrator.",
    )


async def _roles_and_principal(
    state: AdminState, run: RunMode, owner: str | None, kind: str
) -> tuple[tuple[Role, ...], Principal | None]:
    """Read the current roles and Principal of `owner` for server and embedded
    runs through one path. The local run has no stored roles."""
    if run is RunMode.LOCAL:
        return (), None
    if owner is None:
        raise _unreadable("the role of the person is not known", kind=kind)
    try:
        if run is RunMode.EMBEDDED:
            found = await (await state.panel_sessions()).notebook_principal(
                owner
            )
            if found is None:
                raise _unreadable(
                    "the role of the person is not known", kind=kind
                )
            roles, limit = found
        else:
            accounts = await state.accounts()
            roles = await accounts.roles_of(owner)
            limit = None
    except (AccessError, AuthError, NotFoundError, PyMongoError) as error:
        raise _unreadable(
            "the role of the person is not known", kind=kind
        ) from error
    return (
        roles,
        Principal.of(
            owner, roles, limit=limit, non_sensitive=state.non_sensitive()
        ),
    )


def rights_profile_for(state: AdminState, run: RunMode) -> RightsProducer:
    """The producer of the profile: `await produce(owner)` is the JSON text of
    the `RightsProfile` of that person, read now.

    Server and embedded runs both read the person's roles through
    `_roles_and_principal`. The local run has one owner on this machine and
    gets the ceiling of the panel (the policy with no role)."""

    async def produce(owner: str | None) -> str:
        _, principal = await _roles_and_principal(state, run, owner, "rights")
        policy = state._policy(principal)
        try:
            if not await state._connect() or state.database is None:
                raise _unreadable("the database does not answer")
            names = await state.database.list_collection_names(
                authorizedCollections=True
            )
        except PyMongoError as error:
            raise _unreadable("the database does not answer") from error
        index = SensitivityIndex.of(notebook_models(state))
        held_on: dict[str, frozenset[Right]] = {}
        sensitive: dict[str, bool] = {}
        for name in sorted(names):
            if _PATTERN_CHARACTERS & set(name):
                continue  # a name that looks like a pattern is never granted
            held = policy.rights_of(name)
            if Right.READ not in held:
                continue
            held_on[name] = held
            sensitive[name] = index.holds_sensitive(name)
        if len(held_on) > MAX_ENTRIES:
            raise _unreadable("the role reaches too many collections")
        profile = RightsProfile(held=held_on, sensitive=sensitive)
        return profile.model_dump_json()

    return produce


def login_name_for(
    state: AdminState, run: RunMode
) -> Callable[[str | None], Awaitable[str | None]]:
    """The producer of the login name: `await produce(owner)` is the name of
    the notebook login of the role of that person, read now (None for local
    or when no notebook role names one)."""

    async def produce(owner: str | None) -> str | None:
        roles, _ = await _roles_and_principal(state, run, owner, "login")
        holders = [
            role
            for role in roles
            if isinstance(role, AccessRole)
            and Right.NOTEBOOK in role.rights
            and role.notebook_login is not None
        ]
        logins = sorted(
            {
                role.notebook_login
                for role in holders
                if role.notebook_login is not None
            }
        )
        if len(logins) > 1:
            raise NotebookError(
                "your roles name different logins for the notebook: "
                + ", ".join(logins),
                "login",
                hint="Ask an administrator to give you one role that names "
                "the login, or the same login in each.",
            )
        return logins[0] if logins else None

    return produce


@dataclass(frozen=True)
class NotebookReadiness:
    """Whether a person can create and run notebooks right now."""

    ready: bool
    reason: str | None = None
    command: str | None = None
    hint: str | None = None


async def notebook_readiness(
    state: AdminState, run: RunMode, owner: str | None
) -> NotebookReadiness:
    """Upfront readiness check for `/notebook` in server and embedded modes.

    In local mode notebooks run directly against the local connection and are
    always ready. In server/embedded modes every user with `Right.NOTEBOOK`
    needs a single `notebook_login` on their role, and if `notebook_logins` is
    configured on the panel, that login must be present there.
    """
    if run is RunMode.LOCAL:
        return NotebookReadiness(ready=True)
    try:
        roles, _ = await _roles_and_principal(state, run, owner, "login")
    except NotebookError as error:
        return NotebookReadiness(
            ready=False,
            reason=str(error),
            hint=error.beanie_hint,
        )
    nb_roles = [role for role in roles if Right.NOTEBOOK in role.rights]
    role_name = (
        nb_roles[0].name
        if nb_roles
        else (roles[0].name if roles else "<role>")
    )
    logins = sorted(
        {
            role.notebook_login
            for role in nb_roles
            if isinstance(role, AccessRole) and role.notebook_login is not None
        }
    )
    if len(logins) > 1:
        return NotebookReadiness(
            ready=False,
            reason=(
                "Your roles name different notebook logins: "
                + ", ".join(logins)
                + "."
            ),
            hint=(
                "Ask an administrator to give you one role that names the "
                "login, or the same notebook_login in each."
            ),
        )
    if not logins:
        return NotebookReadiness(
            ready=False,
            reason=(
                f"Your role ({role_name}) has no MongoDB notebook login "
                f"(notebook_login) configured. Notebooks in {run.value} mode "
                "require a dedicated read-only MongoDB login."
            ),
            command=f"beanie notebook login-plan --role {role_name}",
            hint=(
                "Generate the read-only MongoDB user plan, configure the "
                "runner with --named-login, and assign --notebook-login on "
                "the role."
            ),
        )
    login_name = logins[0]
    config = getattr(state, "config", None)
    configured = getattr(config, "notebook_logins", None) or {}
    if configured and login_name not in configured:
        known = ", ".join(sorted(configured))
        return NotebookReadiness(
            ready=False,
            reason=(
                f"No notebook runner is configured with the login "
                f"'{login_name}' required by role {role_name} "
                f"(configured logins: {known})."
            ),
            command=f"beanie notebook login-plan --role {role_name}",
            hint=(
                "Add this login to notebook_logins in the panel config and "
                "pass --named-login to the notebook runner."
            ),
        )
    return NotebookReadiness(ready=True)

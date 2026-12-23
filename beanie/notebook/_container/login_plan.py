"""
The plan of a notebook login.

A login of the database for the notebook of a role is the real boundary for
people the operator does not trust: the ward of Beanie in the notebook is not
one, a cell can use its own driver. This module resolves the collections allowed
by one or more stored `AccessRole` objects (via `effective()`, union minus
exclusions, excluding protected service collections and `system.*`) and builds
the MongoDB commands for their shared `notebook_login`. It is a snapshot
printed on demand, not a computation at run time: the operator applies it, and
runs it again when the roles or models change.

What a plan gives is what the strict check of the panel allows (`login_problem`
in `login.py`): reading, on named collections of ONE database, and nothing
else. The password is never in a plan: JSON carries a placeholder, the text
for `mongosh` asks for it at the prompt.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from beanie._rights import Right
from beanie._rights_patterns import Matcher, matches_any
from beanie.auth import Role
from beanie.exceptions import ContainerError
from beanie.notebook._container.login import SYSTEM_DATABASES
from beanie.platform.access._accounts import (
    SERVICE_COLLECTION,
    service_deny_matchers,
)
from beanie.platform.access._role import AccessRole, Collections, effective

PREFIX = "beanie_notebook"
PLACEHOLDER = "<PASSWORD>"

# What a login may do on a collection it is given, and no more. All of them
# are in the list of the read role that the strict check accepts.
COLLECTION_ACTIONS = ("find", "killCursors", "listIndexes", "collStats")


@dataclass(frozen=True)
class Step:
    """One command of MongoDB and the database it is sent to."""

    database: str
    command: dict[str, Any]
    # a step that may find nothing to do (a drop of what is not there): the
    # server answers "not found" and the script goes on
    optional: bool = False


def _fail(text: str, hint: str) -> ContainerError:
    """The plan cannot be made, or would not pass the check of the panel."""
    return ContainerError(text, "login", hint=hint)


def _resolve_roles_and_login(
    roles: Sequence[Role],
) -> tuple[list[AccessRole], str]:
    """Validate that every passed role is an AccessRole with Right.NOTEBOOK
    and that all passed roles share a single valid notebook_login."""
    if not roles:
        raise _fail(
            "the plan needs at least one role",
            "Give at least one role with --role NAME.",
        )
    access_roles: list[AccessRole] = []
    logins_set: set[str] = set()
    for role in roles:
        if not isinstance(role, AccessRole) or role.notebook_login is None:
            raise _fail(
                f"role {role.name!r} does not hold the direct notebook right",
                "Grant Right.NOTEBOOK and set --notebook-login on the role, "
                "or choose a role that holds it.",
            )
        access_roles.append(role)
        logins_set.add(role.notebook_login)
    logins = sorted(logins_set)
    if len(logins) > 1:
        raise _fail(
            "the roles name different notebook logins: " + ", ".join(logins),
            "Pass roles that share the same notebook_login, or run "
            "login-plan separately for each login.",
        )
    return access_roles, logins[0]


def allowed_collections(
    roles: Sequence[AccessRole],
    database_collections: Iterable[str],
    *,
    non_sensitive: frozenset[str] = frozenset(),
    service_collection: str = SERVICE_COLLECTION,
    exclude: Iterable[Matcher] = (),
) -> list[str]:
    """Resolve the database collections readable by `roles` using the same
    service-prefix deny rule as `DataService` and `Effective.holds(Right.READ)`."""
    deny = service_deny_matchers(service_collection, exclude=exclude)
    merged = effective(roles, non_sensitive=non_sensitive)
    return [
        name
        for name in sorted(
            {c for c in database_collections if isinstance(c, str)}
        )
        if name.strip()
        and not matches_any(deny, name)
        and merged.holds(Right.READ, name)
    ]


def login_plan(
    database: str,
    roles: Sequence[Role],
    database_collections: Iterable[str],
    *,
    non_sensitive: frozenset[str] = frozenset(),
    service_collection: str = SERVICE_COLLECTION,
    exclude: Iterable[Matcher] = (),
    replace: bool = False,
) -> list[Step]:
    """The commands that make one MongoDB role and one user for the shared
    `notebook_login` of `roles`, able to read only the collections allowed by
    those roles on `database`. With `replace` the plan first drops the user
    and the role if they exist, so it can be run again when roles or models
    change."""
    if not isinstance(database, str) or not database.strip():
        raise _fail(
            "the plan needs the name of the database",
            "Give the database with --database.",
        )
    if database in SYSTEM_DATABASES:
        raise _fail(
            f"a notebook login is never for the {database} database",
            "Give a user database.",
        )
    access_roles, login = _resolve_roles_and_login(roles)
    chosen = allowed_collections(
        access_roles,
        database_collections,
        non_sensitive=non_sensitive,
        service_collection=service_collection,
        exclude=exclude,
    )
    if not chosen:
        if (
            any(
                role.collections is Collections.NON_SENSITIVE
                for role in access_roles
            )
            and not non_sensitive
        ):
            hint = (
                "A role uses non_sensitive collections; pass --models MODULE "
                "so Beanie can identify non-sensitive collections."
            )
        else:
            hint = (
                "Check the role's collections and exclusions against the "
                "collections in this database."
            )
        raise _fail("no collection is left for the login to read", hint)

    role_name = f"{PREFIX}_{login}"
    steps: list[Step] = []
    if replace:
        steps.append(Step(database, {"dropUser": role_name}, optional=True))
        steps.append(Step(database, {"dropRole": role_name}, optional=True))
    privileges = [
        {
            "resource": {"db": database, "collection": collection},
            "actions": list(COLLECTION_ACTIONS),
        }
        for collection in chosen
    ]
    privileges.append(
        {
            "resource": {"db": database, "collection": ""},
            "actions": ["listCollections"],
        }
    )
    steps.append(
        Step(
            database,
            {"createRole": role_name, "privileges": privileges, "roles": []},
        )
    )
    steps.append(
        Step(
            database,
            {
                "createUser": role_name,
                "pwd": PLACEHOLDER,
                "roles": [{"role": role_name, "db": database}],
            },
        )
    )
    return steps


def render_json(steps: list[Step]) -> str:
    """The commands as they are sent, with the placeholder for the password."""
    return (
        json.dumps(
            [
                {
                    "database": s.database,
                    "command": s.command,
                    **({"optional": True} if s.optional else {}),
                }
                for s in steps
            ],
            indent=2,
        )
        + "\n"
    )


def render_mongosh(steps: list[Step]) -> str:
    """The commands as a script for `mongosh`. The password is asked at the
    prompt, so it is in no file and in no history."""
    lines = [
        "// beanie notebook login-plan: apply with mongosh as a user who may "
        "create roles and users.",
        "// Run it again when the roles or models change; it is a snapshot.",
    ]
    if any(step.optional for step in steps):
        lines.append("const NOT_FOUND = [11, 31]; // user or role not found")
    for step in steps:
        body = dict(step.command)
        text = json.dumps(body, indent=2)
        if "pwd" in body:
            text = text.replace(json.dumps(PLACEHOLDER), "passwordPrompt()", 1)
        call = (
            f"db.getSiblingDB({json.dumps(step.database)}).runCommand({text});"
        )
        if step.optional:
            call = (
                f"try {{ {call} }} catch (e) "
                f"{{ if (!NOT_FOUND.includes(e.code)) throw e; }}"
            )
        lines.append(call)
    return "\n".join(lines) + "\n"

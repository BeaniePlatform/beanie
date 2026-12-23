"""
The entries of the edit log for a change of people, roles and tokens: one
action for each verb, and the detail `target`, with `before` and `after` where
a value changes. Names only, never a secret. The panel and the command line
write the same entries through these functions, so a reader of the log sees
one thing for one change wherever it was made.

`Logger` is the function that writes one entry around one change. The panel's
is `AccountPages.logged` (the person who asked is the user); the command line's
is `operator_logger` (no person, and the detail says `by: command line`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from pymongo.errors import PyMongoError

from beanie._odm.utils.error_text import with_hint
from beanie._rights import Group, Right
from beanie._rights_patterns import Matcher, Name
from beanie.auth import Role
from beanie.exceptions import AccessError, JournalError, NotFoundError
from beanie.platform.access._audited import audited
from beanie.platform.access._journal import JournalStore
from beanie.platform.access._role import AccessRole, effective

DATA = tuple(r for r in Right if r.group is Group.DATA)
ADMIN_EXTRAS = frozenset(r for r in Right if r.group is Group.ADMIN)
OPERATOR = "command line"

Change = Callable[[], Awaitable[Any]]
Logger = Callable[[str, Mapping[str, Any], Change], Awaitable[None]]


class Entry(NamedTuple):
    """One entry of the log: its action and its detail."""

    action: str
    detail: dict[str, Any]


def user_added(name: str, roles: Sequence[str]) -> Entry:
    return Entry(
        "user_add", {"target": name, "before": None, "after": list(roles)}
    )


def user_roles(
    name: str, before: Sequence[str], after: Sequence[str]
) -> Entry:
    return Entry(
        "user_roles",
        {"target": name, "before": list(before), "after": list(after)},
    )


def user_password(name: str) -> Entry:
    """The name only: a password is never in the log."""
    return Entry("user_password", {"target": name})


def user_deleted(name: str, roles: Sequence[str]) -> Entry:
    return Entry(
        "user_delete",
        {"target": name, "before": list(roles), "after": None},
    )


def token_created(owner: str, token: str) -> Entry:
    """The person is the target; the name of the token is the value after
    (never the token itself)."""
    return Entry(
        "token_create", {"target": owner, "before": None, "after": token}
    )


def token_revoked(owner: str, token: str) -> Entry:
    """The person is the target; the name of the token is the value before
    (never the token itself)."""
    return Entry(
        "token_revoke", {"target": owner, "before": token, "after": None}
    )


def role_deleted(name: str) -> Entry:
    return Entry("role_delete", {"target": name})


def notebook_right(action: str, kind: str, target: str) -> Entry:
    """A change of the right to the direct notebook: `grant` or `revoke`. The
    entry names the right and the target, never the text of the warning."""
    return Entry(
        action,
        {"right": Right.NOTEBOOK.value, "kind": kind, "target": target},
    )


def holds_notebook(role: Role) -> bool:
    """Whether a role holds the direct notebook (the administrator does)."""
    return effective([role]).holds(Right.NOTEBOOK)


def roles_hold_notebook(roles: Iterable[Role]) -> bool:
    """Whether any role in `roles` holds the direct notebook."""
    return any(holds_notebook(role) for role in roles)


def named_roles_hold_notebook(
    names: Sequence[str], known: Mapping[str, Role]
) -> bool:
    """Whether any known role named in `names` holds the direct notebook."""
    return any(holds_notebook(known[n]) for n in names if n in known)


async def with_notebook_right(
    log: Logger,
    *,
    had: bool,
    gets: bool,
    kind: str,
    target: str,
    change: Change,
) -> None:
    """Run `change`, wrapping it in a `grant` or `revoke` entry for the direct
    notebook right whenever `gets != had`. Shared by the admin panel and CLI."""
    if gets == had:
        await change()
        return
    await log(
        *notebook_right("grant" if gets else "revoke", kind, target),
        change,
    )


async def logged_with_notebook_right(
    log: Logger,
    entry: Entry,
    *,
    had: bool,
    gets: bool,
    kind: str,
    target: str,
    check: Change,
    change: Change,
) -> None:
    """Make a change of a person that may also give or take the direct
    notebook right. The entry of the action that was asked is the outer one,
    `check` (the rule that may refuse the change) runs inside it and before
    the entry of the right, so a refusal is one failed entry, the one of the
    action, and no entry of its side effect. Shared by the admin panel and
    CLI."""

    async def inside() -> None:
        await check()
        await with_notebook_right(
            log,
            had=had,
            gets=gets,
            kind=kind,
            target=target,
            change=change,
        )

    await log(*entry, inside)


def word(matcher: Matcher) -> str:
    return (
        matcher.name if isinstance(matcher, Name) else f"{matcher.prefix}..."
    )


def rights_words(role: AccessRole | None) -> dict[str, Any] | None:
    if role is None:
        return None
    return {
        "mode": role.mode.value,
        "rights": [r.label for r in DATA if r in role.rights],
    }


def extras_words(role: AccessRole | None) -> list[str]:
    if role is None:
        return []
    return sorted(r.value for r in role.rights if r in ADMIN_EXTRAS)


def where_wire(role: AccessRole | None) -> dict[str, Any] | None:
    if role is None:
        return None
    return {
        "collections": role.collections.value,
        "select": [word(m) for m in role.select],
        "exclude": [word(m) for m in role.exclude],
    }


def role_entries(before: AccessRole | None, made: AccessRole) -> list[Entry]:
    """The entries of saving a role: one for each part that the save changes
    (the rights, the collections, the rights of administration, the use by
    tokens), none for a save that changes nothing."""
    pairs = (
        ("role_rights", rights_words(before), rights_words(made)),
        ("role_collections", where_wire(before), where_wire(made)),
        ("role_extras", extras_words(before), extras_words(made)),
        (
            "role_for_tokens",
            before is not None and before.for_tokens,
            made.for_tokens,
        ),
    )
    return [
        Entry(action, {"target": made.name, "before": was, "after": now})
        for action, was, now in pairs
        if was != now
    ]


async def logged_together(
    log: Logger, entries: Sequence[Entry], change: Change
) -> None:
    """Make the change with every entry written around it. The entries nest:
    each is written before the change, so one that cannot be written closes
    the earlier ones as failed and the change is not made."""
    if not entries:
        await change()
        return
    first, *rest = entries
    await log(
        first.action, first.detail, lambda: logged_together(log, rest, change)
    )


async def log_change(
    journal: JournalStore | None,
    *,
    user: str | None,
    action: str,
    detail: Mapping[str, Any],
    change: Change,
    via: str = "panel",
) -> None:
    """Make a change of people, roles or tokens and write it in the edit log:
    the entry is written BEFORE the change (a change that cannot be written
    is not made) and closed with its result. The one place for every such
    change, in the panel and on the command line; `user` is the person who
    asks, or None for the command line."""
    if journal is None:
        raise AccessError(
            "the edit log is not available, so nothing was changed",
            hint="Turn the history on: AdminConfig(history=True), or "
            "history = true at the top of the config file.",
        )
    try:
        await audited(
            journal,
            user=user,
            action=action,
            collection="",
            doc_ids=[],
            detail=detail,
            write=change,
            affected=lambda _: 1,
            catch=(AccessError, NotFoundError, PyMongoError),
            via=via,
            security=True,
        )
    except JournalError as problem:
        raise AccessError(
            "the edit log cannot be written, so nothing was changed. "
            + with_hint(problem),
            hint="Fix the edit log (see the text), then try again.",
        ) from problem


def operator_logger(journal: JournalStore) -> Logger:
    """The `Logger` of the command line: no person asks, so the entry has no
    user and its detail says `by: command line`."""

    async def write(
        action: str, detail: Mapping[str, Any], change: Change
    ) -> None:
        await log_change(
            journal,
            user=None,
            action=action,
            detail={**detail, "by": OPERATOR},
            change=change,
            via="cli",
        )

    return write

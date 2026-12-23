"""
The right to the notebook with direct database access: the ONE place that holds
its words.

The role form, the role table, the user page, the CLI, the docs and the tests
all read these strings from here, so no surface can word the warning
differently. Plain ASCII, as the panel shows it: the warning must say exactly
and completely what the right gives.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from beanie._rights import NOT_A_HOLDER as NOT_A_HOLDER
from beanie._rights import SELF_GRANT as SELF_GRANT
from beanie._rights_patterns import Matcher, Name
from beanie.platform.access import AccessRole, Collections

LABEL = "Notebook with direct database access"
TAG = "direct notebook"

WARNING = (
    "A person with this right can open a notebook that connects to the "
    "database with the named MongoDB login of this role. The role's "
    "collection limits apply through the MongoDB login made from it. "
    "Inside the collections that login can read, a cell can read all rows "
    "and fields, including sensitive fields, other people's rows and rows "
    "that are marked as deleted, without the limits of the panel. Reads "
    "are not logged one by one: only the start, the stop and every run (a "
    "hash of the code) are. The only boundary is the rights of the MongoDB "
    "login. The local kind runs on this machine with no isolation (the "
    "code can reach whatever the machine can reach); only the container "
    "kind is isolated. Hiding of sensitive fields in Beanie only prevents "
    "accidents (a value printed, logged or saved by chance); it does not "
    "stop anyone who reads the data on purpose. Give this right only to "
    "people who may read every row and field of the collections that login "
    "reaches."
)

SUMMARY = (
    "May open a direct notebook: the role's collection limits apply through "
    "the MongoDB login made from it; inside those collections it reads all "
    "rows and fields (including sensitive fields, other people's rows and "
    "deleted rows)."
)

OFF = (
    "This server has no direct notebook. The operator turns it on in the "
    "config (the notebook place and the notebook login). Until then this "
    "right does nothing."
)

TAKE_AWAY = (
    "Only a person who holds this right can give it; any administrator can "
    "take it away."
)


def second_line(limits: Sequence[str]) -> str | None:
    """The line for a role that has limits, listing the limits it really has
    and no others; a role with none gets no line (None)."""
    if not limits:
        return None
    return (
        f"This role limits: {', '.join(limits)}. In the direct notebook, "
        "these collection limits apply through the MongoDB login made from "
        "this role."
    )


def _words(matchers: Sequence[Matcher]) -> str:
    return ", ".join(
        m.name if isinstance(m, Name) else f"{m.prefix} (prefix)"
        for m in matchers
    )


def limits_of(role: Any) -> list[str]:
    """The limits a role really has, in words, for the second line. A role
    that is not an `AccessRole` has no collections and no mode to limit."""
    if not isinstance(role, AccessRole):
        return []
    found: list[str] = []
    parts: list[str] = []
    if role.collections is Collections.NON_SENSITIVE:
        parts.append("non-sensitive only")
    if role.collections is Collections.SELECTED:
        parts.append(f"selected: {_words(role.select)}")
    if role.exclude:
        parts.append(f"excluded: {_words(role.exclude)}")
    if parts:
        found.append(f"collections ({'; '.join(parts)})")
    if role.mode.value != "full":
        found.append(f"mode ({role.mode.value})")
    return found


def texts(role: Any | None = None) -> dict[str, Any]:
    """Everything a template needs, for one role or (None) for a new one."""
    limits = limits_of(role) if role is not None else []
    return {
        "label": LABEL,
        "tag": TAG,
        "warning": WARNING,
        "summary": SUMMARY,
        "off": OFF,
        "take_away": TAKE_AWAY,
        "second": second_line(limits),
    }

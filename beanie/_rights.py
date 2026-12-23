"""
One list of rights (the rights model).

A right is what a person may do. The data rights name what may be done to a
collection (`read`, `aggregate`, `insert`, ...); the three modes (read-only,
no-delete, full) are ceilings that hold some of them; the other rights
(notebook, assistant, administration) are not about collections. This module
is the one list that names them all, with the name each one is stored under,
a label for the forms, and a group.

The stored names never change: the data rights keep the old action names, the
new data rights `export` and `history` get new ones, and everything that is
not about data starts with `$`, which no collection name can.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum


class Group(StrEnum):
    DATA = "data"  # per collection pattern
    TOOLS = "tools"
    ADMIN = "administration"


class Right(StrEnum):
    """A right, by the name it is stored under."""

    # data, per collection pattern
    READ = "read"
    QUERY = "aggregate"
    EXPORT = "export"
    HISTORY = "history"
    CREATE = "insert"
    EDIT = "update"
    DELETE = "delete"
    # tools
    NOTEBOOK = "$tools:notebook-direct"
    ASSISTANT = "$tools:assistant"
    # administration
    MANAGE_USERS = "$admin:users"
    MANAGE_ROLES = "$admin:roles"
    MANAGE_TOKENS = "$admin:tokens"
    # who may let new people in; named, never by a star
    APPROVE_ACCOUNTS = "$admin:approve"

    @property
    def group(self) -> Group:
        return _GROUPS[self]

    @property
    def label(self) -> str:
        """The words of the role form: View, Add, Change, Delete."""
        return _LABELS[self]


_DATA = (
    Right.READ,
    Right.QUERY,
    Right.EXPORT,
    Right.HISTORY,
    Right.CREATE,
    Right.EDIT,
    Right.DELETE,
)
DATA_RIGHTS = _DATA
# the rights that write: none of them works without View on the collection
WRITE_RIGHTS = (Right.CREATE, Right.EDIT, Right.DELETE)
# refusal texts for granting Right.NOTEBOOK (shared by Accounts and notebook UI)
SELF_GRANT = (
    "You cannot give this right to yourself or to a role you hold. Another "
    "person who holds it must do that."
)
NOT_A_HOLDER = (
    "Only a person who holds the right to the notebook with direct "
    "database access can give it."
)
_GROUPS = {
    **dict.fromkeys(_DATA, Group.DATA),
    Right.NOTEBOOK: Group.TOOLS,
    Right.ASSISTANT: Group.TOOLS,
    Right.MANAGE_USERS: Group.ADMIN,
    Right.MANAGE_ROLES: Group.ADMIN,
    Right.MANAGE_TOKENS: Group.ADMIN,
    Right.APPROVE_ACCOUNTS: Group.ADMIN,
}
_LABELS = {
    Right.READ: "View",
    Right.QUERY: "Query",
    Right.EXPORT: "Export",
    Right.HISTORY: "History",
    Right.CREATE: "Add",
    Right.EDIT: "Change",
    Right.DELETE: "Delete",
    Right.NOTEBOOK: "Direct notebook",
    Right.ASSISTANT: "Assistant",
    Right.MANAGE_USERS: "Manage users",
    Right.MANAGE_ROLES: "Manage roles",
    Right.MANAGE_TOKENS: "Manage tokens",
    Right.APPROVE_ACCOUNTS: "Approve accounts",
}


# ---------------------------------------------------------------- the full set


def every_right() -> frozenset[Right]:
    """
    The rights a role stores by name: the data rights, the rights of tools and
    the rights of administration. It is read from the registry, so a right
    added to the list is part of it from that day.
    """
    return frozenset(
        r for r in Right if r.group in (Group.DATA, Group.TOOLS, Group.ADMIN)
    )


def without_blind_writes(rights: Iterable[Right]) -> frozenset[Right]:
    """The rights with the writes taken out when View is not among them: a
    right to add, change or delete works only together with View."""
    held = frozenset(rights)
    if Right.READ in held:
        return held
    return held.difference(WRITE_RIGHTS)

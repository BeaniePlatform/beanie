from __future__ import annotations

from enum import StrEnum

from beanie._rights import Right
from beanie.exceptions import AccessError

_READ_ONLY = frozenset({Right.READ, Right.QUERY, Right.EXPORT, Right.HISTORY})
_NO_DELETE = _READ_ONLY | {Right.CREATE, Right.EDIT}
_FULL = _NO_DELETE | {Right.DELETE}


class RunMode(StrEnum):
    """
    How a panel or an MCP server is run: `local` is one person on their own
    machine, `server` a shared deployment with a login, `embedded` a panel
    inside the site of a host (admin only).
    """

    LOCAL = "local"
    SERVER = "server"
    EMBEDDED = "embedded"


class Way(StrEnum):
    """How a write reaches the documents: by a query (a filter and operators,
    no hook and no validation of the model) or by object (the documents are
    loaded as instances and written with the calls of the model)."""

    QUERY = "query"
    OBJECT = "object"


class Keep(StrEnum):
    """Sentinel for keeping history journal entries without expiry."""

    FOREVER = "forever"


class NotebookMode(StrEnum):
    """How the admin panel runs notebooks: off, local process, or isolated container."""

    OFF = "off"
    LOCAL = "local"
    CONTAINER = "container"


class Mode(StrEnum):
    """
    How much a session may do. Each mode contains the one before it, so the
    modes are ordered: `READ_ONLY < NO_DELETE < FULL`.

    A mode is a ceiling, never a grant: what the database user is really
    allowed to do, and per-collection overrides, can only lower it further.
    """

    READ_ONLY = "read-only"
    NO_DELETE = "no-delete"
    FULL = "full"

    def _rank(self) -> int:
        return list(Mode).index(self)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Mode):
            return NotImplemented
        return self._rank() < other._rank()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Mode):
            return NotImplemented
        return self._rank() <= other._rank()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Mode):
            return NotImplemented
        return self._rank() > other._rank()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Mode):
            return NotImplemented
        return self._rank() >= other._rank()

    @property
    def rights(self) -> frozenset[Right]:
        """The data rights this mode allows."""
        return {
            Mode.READ_ONLY: _READ_ONLY,
            Mode.NO_DELETE: _NO_DELETE,
            Mode.FULL: _FULL,
        }[self]

    @classmethod
    def parse(cls, text: str) -> Mode:
        normalized = text.strip().lower().replace("_", "-")
        for mode in cls:
            if mode.value == normalized:
                return mode
        valid = ", ".join(mode.value for mode in cls)
        raise AccessError(
            f"unknown mode {text!r}", hint=f"Use one of: {valid}."
        )

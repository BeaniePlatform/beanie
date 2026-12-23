"""
The presets of roles: ONE table.

A preset is a starting point for a role: the ceiling, the way it chooses its
collections and the rights it holds. The role form and `role create --preset`
read this table. A role made from a preset is stored as an ordinary
`AccessRole`; nothing remembers the preset, so a role that was edited away
from it is simply "custom".

There is no preset `admin`: the administrator is the built-in object
`ADMINISTRATOR`, a person can give only what they hold, and a custom role with
the full set is refused. Only `analyst` holds the direct notebook. The flag
`allow_hard_delete` of the server is a lock above the right Delete: a hard
delete needs both.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Matcher
from beanie.exceptions import AccessError
from beanie.platform.access._role import AccessRole, Collections


@dataclass(frozen=True, slots=True)
class Preset:
    name: str
    summary: str
    mode: Mode
    rights: frozenset[Right]
    # a preset that needs named collections (the guest) selects them
    needs_collections: bool = False

    def role(
        self,
        name: str,
        select: Iterable[Matcher] = (),
        *,
        notebook_login: str | None = None,
    ) -> AccessRole:
        """The role made from this preset."""
        chosen = tuple(dict.fromkeys(select))
        if self.needs_collections and not chosen:
            raise AccessError(
                f"the preset {self.name} needs at least one collection",
                hint="Name the collections this role may read: "
                "select=[Name('orders')].",
            )
        return AccessRole(
            name=name,
            mode=self.mode,
            collections=(
                Collections.SELECTED
                if self.needs_collections
                else Collections.ALL
            ),
            select=chosen,
            rights=self.rights,
            notebook_login=notebook_login,
        )


_READ_SIDE = Mode.READ_ONLY.rights

PRESETS = (
    Preset(
        "viewer",
        "Reads, queries, exports and sees the history of every collection.",
        Mode.READ_ONLY,
        _READ_SIDE | {Right.ASSISTANT},
    ),
    Preset(
        "editor",
        "A viewer who also adds and changes documents.",
        Mode.NO_DELETE,
        Mode.NO_DELETE.rights | {Right.ASSISTANT},
    ),
    Preset(
        "guest",
        "Reads only the collections you name, nothing else.",
        Mode.READ_ONLY,
        frozenset({Right.READ}),
        needs_collections=True,
    ),
    Preset(
        "analyst",
        "Reads, queries, exports, sees the history, asks the assistant and "
        "uses the notebook with direct database access; changes nothing.",
        Mode.READ_ONLY,
        _READ_SIDE | {Right.ASSISTANT, Right.NOTEBOOK},
    ),
    Preset(
        "read-only-strict",
        "Reads and queries only: no export, no history, no assistant.",
        Mode.READ_ONLY,
        frozenset({Right.READ, Right.QUERY}),
    ),
)
_BY_NAME = {item.name: item for item in PRESETS}


def preset(name: str) -> Preset:
    """The preset of that name, or an error that lists the names."""
    try:
        return _BY_NAME[name]
    except KeyError:
        raise AccessError(
            f"there is no preset '{name}'",
            hint="Presets: " + ", ".join(_BY_NAME) + ".",
        ) from None


def presets_of(role: AccessRole) -> tuple[str, ...]:
    """
    The presets a role equals, in the order of the table; none means the role
    is "custom". Two presets could hold the same; then both are named.
    """
    return tuple(
        item.name
        for item in PRESETS
        if role.mode is item.mode
        and role.rights == item.rights
        and not role.exclude
        and (
            role.collections is Collections.SELECTED
            if item.needs_collections
            else role.collections is Collections.ALL
        )
    )

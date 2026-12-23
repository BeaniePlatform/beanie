"""
What the database user is really allowed to do.

The configured mode is a ceiling. The server knows the user's privileges, and
`probe` reads them with `connectionStatus` so that a read-only database user
never gets write abilities just because the mode says `full`.

Privileges are listed per resource: everything, one database, or one
collection. They are turned into the same capabilities the policy uses. When
the server does not authenticate anyone, or cannot say, the limits are
unknown and the mode alone decides.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie._modes import Mode
from beanie._rights import Right
from beanie.exceptions import AccessError

log = logging.getLogger("beanie.platform.access")

_RIGHTS_BY_ACTION: dict[str, frozenset[Right]] = {
    "find": Mode.READ_ONLY.rights,
    "insert": frozenset({Right.CREATE}),
    "update": frozenset({Right.EDIT}),
    "remove": frozenset({Right.DELETE}),
}


def _rights(
    actions: Collection[str], *, soft_delete: bool
) -> frozenset[Right]:
    """The rights these actions give. On a soft delete collection a delete
    only marks the row, which is an `update`, so `update` gives the delete
    right there and `remove` does not."""
    found: set[Right] = set()
    for action in actions:
        found |= _RIGHTS_BY_ACTION.get(action, frozenset())
    if soft_delete:
        found.discard(Right.DELETE)
        if "update" in actions:
            found.add(Right.DELETE)
    return frozenset(found)


@dataclass(frozen=True, slots=True, kw_only=True)
class Privileges:
    """
    The privileges of the connected user.

    `restricted` is false when the limits are unknown (no authentication or
    an unreadable reply); `granted` then returns None.
    """

    restricted: bool = False
    resources: tuple[tuple[str, str, frozenset[str]], ...] = ()
    # The server was asked and the check itself failed, which is different
    # from "no authentication, so no limits".
    failed: bool = False

    def granted(
        self,
        database: str,
        collections: Collection[str],
        soft_delete: Collection[str] = (),
    ) -> dict[str, frozenset[Right]] | None:
        """
        Rights per collection, with `*` for collections not listed.
        `soft_delete` names the collections whose delete only marks a row.
        Returns None when the limits are unknown.
        """
        if not self.restricted:
            return None
        result = {
            name: self._for(database, name, name in soft_delete)
            for name in collections
        }
        result["*"] = self._for(database, None, False)
        return result

    def _for(
        self, database: str, collection: str | None, soft_delete: bool
    ) -> frozenset[Right]:
        actions: set[str] = set()
        for db, coll, granted in self.resources:
            if db not in ("", database):
                continue
            if coll == "" or coll == collection:
                actions |= granted
        return _rights(actions, soft_delete=soft_delete)


def parse_privileges(status: Mapping[str, Any]) -> Privileges:
    """Read a `connectionStatus` reply that was asked for privileges."""
    info = status.get("authInfo")
    if not isinstance(info, Mapping) or not info.get("authenticatedUsers"):
        return Privileges()
    resources: list[tuple[str, str, frozenset[str]]] = []
    for entry in info.get("authenticatedUserPrivileges") or ():
        resource = entry.get("resource") or {}
        if "db" not in resource or "collection" not in resource:
            continue
        resources.append(
            (
                resource["db"],
                resource["collection"],
                frozenset(entry.get("actions") or ()),
            )
        )
    return Privileges(restricted=True, resources=tuple(resources))


async def probe(
    database: AsyncDatabase[Any], *, strict: bool = False
) -> Privileges:
    """
    Ask the server what the connected user may do.

    A failed check gives `Privileges(failed=True)`, whose limits are unknown.
    With `strict` it raises instead: use it when the connection is
    authenticated, because there a failure must not look like "no limits".
    """
    try:
        reply = await database.command(
            {"connectionStatus": 1, "showPrivileges": True}
        )
    except PyMongoError as error:
        if strict:
            raise AccessError(
                "could not read the privileges of the database user",
                hint="Check the connection and that the user may run "
                "connectionStatus.",
            ) from error
        log.warning(
            "could not read the privileges of the database user, so the "
            "mode alone limits what is allowed: %s",
            error,
        )
        return Privileges(failed=True)
    return parse_privileges(reply)

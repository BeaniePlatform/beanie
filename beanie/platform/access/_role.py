"""
The one rights model of the data side: the role of a person (`AccessRole`),
the ONE merge of the roles of a person (`effective`) and the answer it gives
(`Effective`).

A role chooses its collections once (`Collections`), may exclude collections,
has a `mode` that is its ceiling on the collections it allows, and lists the
rights it holds. The person holds the UNION of the collections of their roles,
minus the exclusions of ANY role; a data right counts on a collection only
through a role that allows it and whose ceiling includes the right; a token
only narrows; the administrator comes only from the built-in object
`ADMINISTRATOR`. The code that decides a request asks `Effective`, nothing
else.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import TypeAdapter, model_validator

from beanie._modes import Mode
from beanie._rights import (
    DATA_RIGHTS,
    WRITE_RIGHTS,
    Group,
    Right,
    every_right,
    without_blind_writes,
)
from beanie._rights_patterns import Matcher, Name, matches_any
from beanie.auth import ADMINISTRATOR, Role, TokenLimit
from beanie.auth._right_names import Authority, resolve_right
from beanie.exceptions import AccessError

_MATCHERS = TypeAdapter(tuple[Matcher, ...])
_RIGHT_TYPES: tuple[type[StrEnum], ...] = (Right, Authority)
_SESSION_ONLY_RIGHTS: frozenset[StrEnum] = frozenset(
    {
        Authority.ADMINISTER,
        Right.NOTEBOOK,
        *(r for r in Right if r.group is Group.ADMIN),
    }
)

NOTEBOOK_LOGIN_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")


def check_notebook_login(name: object) -> str:
    """The name of a login of the notebook: only a name, never the string of
    the login. The same rule makes the names in `login-plan`."""
    if not isinstance(name, str) or not NOTEBOOK_LOGIN_NAME.fullmatch(name):
        raise AccessError(
            f"{name!r} is not a name for a notebook login",
            hint="Use lower case letters, digits and _, starting with a "
            "letter, 32 characters at most.",
        )
    return name


BLIND_WRITE_HINT = (
    "A right to add, change or delete works only together with View: ask "
    "for View on the collection too."
)


def refuse_blind_writes(rights: Iterable[StrEnum], whose: str) -> None:
    """A grant that lists a write right and not View is refused: it would
    give nothing, because every write needs View on its collection."""
    held = frozenset(rights)
    dropped = held - without_blind_writes(
        r for r in held if isinstance(r, Right)
    )
    blind = [r.label for r in WRITE_RIGHTS if r in dropped]
    if blind:
        raise AccessError(
            f"{whose} holds {', '.join(blind)} without View",
            hint=BLIND_WRITE_HINT,
        )


class Collections(StrEnum):
    """How a role chooses its collections, once for the whole role."""

    ALL = "all"
    NON_SENSITIVE = "non_sensitive"
    SELECTED = "selected"


COLLECTIONS_CHOICES: tuple[str, ...] = tuple(
    dict.fromkeys(
        word
        for member in Collections
        for word in (member.value, member.value.replace("_", "-"))
    )
)


def parse_collections(text: str) -> Collections:
    """Parse a `Collections` selector, accepting both hyphen and underscore spellings."""
    normalized = text.replace("-", "_")
    try:
        return Collections(normalized)
    except ValueError as error:
        known = ", ".join(COLLECTIONS_CHOICES)
        raise AccessError(
            f"unknown collections selector {text!r}",
            hint=f"Use one of: {known}.",
        ) from error


class AccessRole(Role):
    """A role with its collections: `mode` is the ceiling of the role on the
    collections it allows, `rights` are what it holds (data rights count
    there, the others count everywhere), `exclude` is never reached."""

    mode: Mode = Mode.READ_ONLY
    collections: Collections = Collections.SELECTED
    select: tuple[Matcher, ...] = ()
    exclude: tuple[Matcher, ...] = ()
    # the role may be the pattern of a token; it changes nothing for
    # the people who hold the role
    for_tokens: bool = False
    # the login of the database that the notebook of this role uses
    notebook_login: str | None = None

    @model_validator(mode="after")
    def _collections_and_list_agree(self) -> AccessRole:
        if self.collections is Collections.SELECTED:
            if not self.select:
                raise AccessError(
                    "a role that selects collections names at least one",
                    hint="Give select=[Name('orders')] (or Prefix('orders')),"
                    " or choose collections=Collections.ALL or "
                    "Collections.NON_SENSITIVE.",
                )
        elif self.select:
            raise AccessError(
                f"a list of collections goes with selected, not with "
                f"{self.collections.value}",
                hint="Use collections=Collections.SELECTED with select=[...]"
                ", or leave the list out.",
            )
        return self

    @model_validator(mode="after")
    def _notebook_login_matches_right(self) -> AccessRole:
        if Right.NOTEBOOK in self.rights:
            if not self.notebook_login:
                raise AccessError(
                    "a role with the direct notebook right must name its "
                    "notebook_login",
                    hint="Give notebook_login='analysts' (lower case letters, "
                    "digits and _, starting with a letter), or leave "
                    "Right.NOTEBOOK out.",
                )
            check_notebook_login(self.notebook_login)
        elif self.notebook_login is not None:
            raise AccessError(
                "a login for the notebook goes with the right to the direct "
                "notebook, which this role does not hold",
                hint="Give the right (rights={Right.NOTEBOOK}), or leave the "
                "login out.",
            )
        return self

    @property
    def is_full_set(self) -> bool:
        """Whether the role holds every right on every collection, which only
        the built-in administrator may."""
        return (
            self.mode is Mode.FULL
            and self.collections is Collections.ALL
            and not self.exclude
            and self.rights >= every_right()
        )


def _part_reaches(
    part: AccessRole, collection: str, non_sensitive: frozenset[str]
) -> bool:
    match part.collections:
        case Collections.ALL:
            return True
        case Collections.NON_SENSITIVE:
            return collection in non_sensitive
        case Collections.SELECTED:
            return matches_any(part.select, collection)


def _part_holds(part: AccessRole, right: StrEnum) -> bool:
    return (
        right in DATA_RIGHTS
        and right in part.rights
        and right in part.mode.rights
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Effective:
    """What a person holds, merged from their roles (and narrowed by a token).
    Built only by `effective()`."""

    administrator: bool
    parts: tuple[AccessRole, ...]
    excluded: tuple[Matcher, ...]
    others: frozenset[StrEnum]
    limit: TokenLimit | None
    non_sensitive: frozenset[str]
    token: bool = False

    def _reaches(self, collection: str) -> bool:
        if self.limit is not None and self.limit.collections is not None:
            if not matches_any(self.limit.collections, collection):
                return False
        return True

    def _cut(self, collection: str) -> bool:
        """Whether an exclusion of a role takes the collection away (the
        administrator is not cut)."""
        return not self.administrator and matches_any(
            self.excluded, collection
        )

    def _part_has_data_right(self, part: AccessRole) -> bool:
        """Whether `part` grants at least one data right under this token limit."""
        return any(
            _part_holds(part, right)
            and (
                self.limit is None
                or (
                    right in self.limit.rights
                    and right in self.limit.mode.rights
                )
            )
            for right in DATA_RIGHTS
        )

    def mode_on(self, collection: str) -> Mode | None:
        """The ceiling on a collection: the highest ceiling of the roles that
        allow it with at least one data right, never above the token; None when
        nothing is allowed."""
        if not self._reaches(collection) or self._cut(collection):
            return None
        if self.administrator:
            if self.limit is not None and not any(
                right in self.limit.rights and right in self.limit.mode.rights
                for right in DATA_RIGHTS
            ):
                return None
            found: Mode | None = Mode.FULL
        else:
            found = max(
                (
                    part.mode
                    for part in self.parts
                    if _part_reaches(part, collection, self.non_sensitive)
                    and self._part_has_data_right(part)
                ),
                default=None,
            )
        if found is not None and self.limit is not None:
            found = min(found, self.limit.mode)
        return found

    def sees(self, collection: str) -> bool:
        return self.mode_on(collection) is not None

    def holds(self, right: StrEnum, collection: str | None = None) -> bool:
        """Whether the person holds a right. A data right is asked on a
        collection (through a role that allows it and whose ceiling has it);
        without one, it means every collection. Any other right is held by
        the union of the roles."""
        if self.limit is not None and right not in self.limit.rights:
            return False
        if right not in DATA_RIGHTS:
            if self.token and (
                self.limit is None or right in _SESSION_ONLY_RIGHTS
            ):
                return False
            return self.administrator or right in self.others
        if collection is None:
            return self._everywhere(right)
        if not self._reaches(collection) or self._cut(collection):
            return False
        if self.limit is not None and right not in self.limit.mode.rights:
            return False
        if self.administrator:
            return True
        return any(
            _part_holds(part, right)
            for part in self.parts
            if _part_reaches(part, collection, self.non_sensitive)
        )

    def top_mode(self) -> Mode:
        """The highest ceiling of the person on any collection."""
        if self.administrator:
            return Mode.FULL
        return max((part.mode for part in self.parts), default=Mode.READ_ONLY)

    def rights_somewhere(self) -> frozenset[StrEnum]:
        """The rights the person holds on at least one collection, and the
        rights that are not about data."""
        if self.administrator:
            found: set[StrEnum] = set(every_right())
        else:
            found = set(self.others)
            for part in self.parts:
                found |= {r for r in part.rights if _part_holds(part, r)}
        if self.token:
            if self.limit is None:
                found = {r for r in found if r in DATA_RIGHTS}
            else:
                found -= _SESSION_ONLY_RIGHTS
        if self.limit is not None:
            # a token narrows the person: its rights, and for a data right
            # its own ceiling
            found = {
                r
                for r in found
                if r in self.limit.rights
                and (r not in DATA_RIGHTS or r in self.limit.mode.rights)
            }
        return frozenset(found)

    def reaches(self, matcher: Matcher) -> bool:
        """Whether every collection the matcher names is one the person
        reaches (so a token for it gives away nothing the person lacks)."""
        if self.administrator:
            return True
        if any(matcher.meets(taken) for taken in self.excluded):
            return False
        return any(self._part_has(part, matcher) for part in self.parts)

    def _everywhere(self, right: StrEnum) -> bool:
        if self.limit is not None and (
            self.limit.collections is not None
            or right not in self.limit.mode.rights
        ):
            return False
        if self.administrator:
            return True
        return not self.excluded and any(
            part.collections is Collections.ALL and _part_holds(part, right)
            for part in self.parts
        )

    def holds_all(self, role: AccessRole) -> bool:
        """Whether the person holds everything the role would give: the
        collections, the ceiling, every right it lists, the exclusions of the
        person. What a person hands out never exceeds what they hold."""
        return not self.problems(role)

    def _notebook_logins(self) -> frozenset[str]:
        """The notebook logins held by this person through their roles."""
        return frozenset(
            part.notebook_login
            for part in self.parts
            if Right.NOTEBOOK in part.rights
            and part.notebook_login is not None
        )

    def problems(self, role: AccessRole) -> list[str]:
        """What the person may not give with this role, as sentences for the
        form and the commands (empty: they may give all of it)."""
        if self.token:
            return ["a token cannot give a role"]
        if self.administrator:
            return []
        found: list[str] = []
        held = self.rights_somewhere()
        for right in sorted(role.rights - held, key=_order):
            found.append(
                f"{_name(right)}: you do not hold it, so you cannot give it. "
                f"Ask someone who holds {_name(right)}."
            )
        if (
            Right.NOTEBOOK in role.rights
            and Right.NOTEBOOK in held
            and role.notebook_login is not None
            and role.notebook_login not in self._notebook_logins()
        ):
            found.append(
                f"the notebook login {role.notebook_login!r} of role "
                f"{role.name!r} is not among your notebook logins, so you "
                "cannot give it."
            )
        if self.top_mode() < role.mode:
            found.append(
                f"the mode {role.mode.value} is above your own "
                f"({self.top_mode().value}), so you cannot give it."
            )
        if not self._covered(role):
            found.append(
                "the collections of the role go beyond the ones you hold "
                "with these rights and this mode, so you cannot give them."
            )
        if not self._keeps_the_exclusions(role):
            found.append(
                "the role would reach a collection that one of your roles "
                "excludes; exclude it in the role too."
            )
        return found

    def _covered(self, role: AccessRole) -> bool:
        """Every collection the role reaches is reached by ONE role of the
        person that has the ceiling and the data rights it lists."""
        data = [r for r in role.rights if r in DATA_RIGHTS]
        usable = [
            part
            for part in self.parts
            if role.mode <= part.mode
            and all(_part_holds(part, r) for r in data)
        ]
        match role.collections:
            case Collections.ALL:
                return any(p.collections is Collections.ALL for p in usable)
            case Collections.NON_SENSITIVE:
                return any(
                    p.collections is not Collections.SELECTED for p in usable
                )
            case Collections.SELECTED:
                return all(
                    any(self._part_has(part, matcher) for part in usable)
                    for matcher in role.select
                )

    def _part_has(self, part: AccessRole, matcher: Matcher) -> bool:
        if part.collections is Collections.ALL:
            return True
        if part.collections is Collections.NON_SENSITIVE:
            return (
                isinstance(matcher, Name)
                and matcher.name in self.non_sensitive
            )
        return any(held.covers(matcher) for held in part.select)

    def _keeps_the_exclusions(self, role: AccessRole) -> bool:
        for taken in self.excluded:
            if any(mine.covers(taken) for mine in role.exclude):
                continue
            if role.collections is Collections.SELECTED:
                if any(taken.meets(wanted) for wanted in role.select):
                    return False
            else:
                return False
        return True


def _order(right: StrEnum) -> int:
    return list(Right).index(right) if isinstance(right, Right) else 99


def _name(right: StrEnum) -> str:
    return right.label if isinstance(right, Right) else right.value


LOCAL_ROLE = AccessRole(
    name="local",
    description="What the local MCP reads: View and Query, every collection.",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.QUERY}),
)


def effective(
    roles: Iterable[Role],
    *,
    limit: TokenLimit | None = None,
    non_sensitive: frozenset[str] = frozenset(),
    token: bool = False,
) -> Effective:
    """THE merge of the roles of a person.
    `non_sensitive` are the names of the collections whose models hold no
    sensitive field, the one index the caller owns."""
    parts: list[AccessRole] = []
    excluded: list[Matcher] = []
    others: set[StrEnum] = set()
    administrator = False
    for role in roles:
        if role is ADMINISTRATOR:
            administrator = True
            continue
        data = {right for right in role.rights if right in DATA_RIGHTS}
        others |= role.rights - data
        if isinstance(role, AccessRole):
            excluded.extend(role.exclude)
            parts.append(role)
    return Effective(
        administrator=administrator,
        parts=tuple(parts),
        excluded=tuple(dict.fromkeys(excluded)),
        others=frozenset(others),
        limit=limit,
        non_sensitive=non_sensitive,
        token=token or limit is not None,
    )


def role_to_wire(role: Role) -> dict[str, Any]:
    """Serialize a Role (built-in ADMINISTRATOR, AccessRole, or plain Role)
    to its wire dictionary form."""
    if role is ADMINISTRATOR:
        return {"builtin": ADMINISTRATOR.name}
    base: dict[str, Any] = {
        "name": role.name,
        "description": role.description,
        "rights": sorted(r.value for r in role.rights),
    }
    if isinstance(role, AccessRole):
        return {
            **base,
            "kind": "access",
            "mode": role.mode.value,
            "collections": role.collections.value,
            "select": list(_MATCHERS.dump_python(role.select)),
            "exclude": list(_MATCHERS.dump_python(role.exclude)),
            "for_tokens": role.for_tokens,
            "notebook_login": role.notebook_login,
        }
    return {**base, "kind": "role"}


def role_from_wire(wire: Mapping[str, Any]) -> Role:
    """Reconstruct a Role from `role_to_wire`."""
    if wire.get("builtin") == ADMINISTRATOR.name:
        return ADMINISTRATOR
    rights = frozenset(
        resolve_right(str(word), _RIGHT_TYPES)
        for word in wire.get("rights", ())
    )
    if wire.get("kind") == "access":
        return AccessRole(
            name=str(wire["name"]),
            description=str(wire.get("description", "")),
            rights=rights,
            mode=Mode(str(wire["mode"])),
            collections=Collections(str(wire["collections"])),
            select=_MATCHERS.validate_python(wire.get("select", ())),
            exclude=_MATCHERS.validate_python(wire.get("exclude", ())),
            for_tokens=bool(wire.get("for_tokens", False)),
            notebook_login=wire.get("notebook_login"),
        )
    return Role(
        name=str(wire["name"]),
        description=str(wire.get("description", "")),
        rights=rights,
    )


__all__ = ["AccessRole", "Collections", "Effective", "effective"]

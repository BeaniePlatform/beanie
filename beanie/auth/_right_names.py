"""The names of the rights of an `Auth`: the enums, the lookup of a stored
name, and the checks that keep two rights from sharing one name."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum

from beanie._modes import Mode
from beanie._rights import Right
from beanie.exceptions import AuthSetupError


class Authority(StrEnum):
    """The rights of the auth itself."""

    ADMINISTER = "$auth:administer"
    # lets a token (not a browser session) link or unlink the provider
    # accounts of its user
    LINK_ACCOUNTS = "$auth:link-accounts"


_OLD_FORM = "*?:"


def resolve_right(
    name: str, types: Iterable[type[StrEnum]], *, role: str | None = None
) -> StrEnum:
    """The member that a stored name stands for, from the enums of `Auth`."""
    types = (Authority, Right, *types)
    for enum in types:
        try:
            return enum(name)
        except ValueError:
            continue
    known = ", ".join(sorted({m.value for enum in types for m in enum}))
    holder = f"the role {role!r} holds the right " if role else ""
    hint = (
        "Add the enum that defines it: Auth(right_types=[...]). "
        f"Known rights: {known}."
    )
    if any(char in name for char in _OLD_FORM):
        hint += (
            " Collections are not rights of the auth, they go in an "
            "AccessRole: AccessRole(collections=Collections.SELECTED, "
            'select=[Prefix("orders")], mode=Mode.READ_ONLY).'
        )
    raise AuthSetupError(
        f"{holder}{name!r}, which no enum of this Auth has"
        if role
        else f"{name!r} is not a right: no enum of this Auth has it",
        hint=hint,
    )


class RightRegistry:
    """The enums whose members are the rights of one `Auth`: ours (`Right`
    and `Authority`) and the ones the host gives in `right_types`."""

    def __init__(self, right_types: Iterable[type[StrEnum]]) -> None:
        listed: list[type[StrEnum]] = []
        for enum in (Authority, Right, *right_types):
            if not (isinstance(enum, type) and issubclass(enum, StrEnum)):
                raise AuthSetupError(
                    f"right_types holds {enum!r}, which is not a StrEnum",
                    hint="List the enums, for example "
                    "Auth(right_types=[Invoice]).",
                )
            if enum not in listed:
                listed.append(enum)
        owner: dict[str, type[StrEnum]] = {}
        modes = {mode.value for mode in Mode}
        for enum in listed:
            for member in enum:
                if len(member.value.split()) != 1:
                    raise AuthSetupError(
                        f"the right {member.value!r} of {enum.__name__} has "
                        "spaces or none",
                        hint="A right name is one word, as it is written in "
                        "the scope of a token.",
                    )
                if member.value in modes:
                    raise AuthSetupError(
                        f"the right {member.value!r} of {enum.__name__} is "
                        "spelled like a mode",
                        hint="Rename it: the scope of a token starts with a "
                        "mode word.",
                    )
                if owner.setdefault(member.value, enum) is not enum:
                    raise AuthSetupError(
                        f"the right {member.value!r} is defined by "
                        f"{owner[member.value].__name__} and by "
                        f"{enum.__name__}",
                        hint="Give each right one name in one enum.",
                    )
        self.types: tuple[type[StrEnum], ...] = tuple(listed)

    def member(self, name: str, *, role: str | None = None) -> StrEnum:
        return resolve_right(name, self.types, role=role)

    def check(self, right: object) -> StrEnum:
        """The right itself when an enum of this Auth has it, else an error
        that says what to pass."""
        if isinstance(right, StrEnum):
            if type(right) in self.types:
                return right
            raise AuthSetupError(
                f"the right {right.value!r} belongs to {type(right).__name__}"
                ", which this Auth does not list",
                hint=f"Add it: Auth(right_types=[{type(right).__name__}]).",
            )
        text = str(right)
        hint = (
            "Pass a member of a right enum, for example Right.READ, not a "
            "text."
        )
        if any(char in text for char in _OLD_FORM):
            hint += (
                " Collections go in an AccessRole: AccessRole("
                'collections=Collections.SELECTED, select=[Prefix("orders")]'
                ", mode=Mode.READ_ONLY)."
            )
        raise AuthSetupError(f"{text!r} is not a right", hint=hint)

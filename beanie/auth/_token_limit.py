"""
What a token may do, as a typed value. A token only narrows what its person
holds. It carries a ceiling of the mode, a set of right names and, optionally,
a list of collections. At the edge (the row of the token, the claims of a JWT)
it is `{"scope": "read-only read", "collections": [{"prefix": "Order"}]}`: the
mode first, then the right names, then the list of matchers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, TypeAdapter, field_validator

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Matcher
from beanie.auth._right_names import resolve_right
from beanie.exceptions import AuthSetupError

_MATCHERS = TypeAdapter(tuple[Matcher, ...])


class TokenLimit(BaseModel):
    """The ceiling of a token: the mode, the rights it names, the collections
    it may reach (None: the collections of its person stay)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Mode
    rights: frozenset[StrEnum] = frozenset()
    collections: tuple[Matcher, ...] | None = None

    @field_validator("rights")
    @classmethod
    def _never_the_notebook(
        cls, rights: frozenset[StrEnum]
    ) -> frozenset[StrEnum]:
        if Right.NOTEBOOK in rights:
            raise AuthSetupError(
                "a token never carries the notebook right: a token only "
                "narrows, and the direct notebook is opened by the person. "
                "Name data rights, for example rights={Right.READ}.",
                hint="Remove Right.NOTEBOOK and pass data rights such as rights={Right.READ}.",
            )
        return rights

    def wire(self) -> dict[str, Any]:
        """The form at the edge: the scope text and the matchers."""
        words = [self.mode.value, *sorted(r.value for r in self.rights)]
        found: dict[str, Any] = {"scope": " ".join(words)}
        if self.collections is not None:
            found["collections"] = list(
                _MATCHERS.dump_python(self.collections)
            )
        return found

    @classmethod
    def from_wire(
        cls,
        wire: Mapping[str, Any],
        *,
        right_types: Iterable[type[StrEnum]] = (),
    ) -> TokenLimit:
        """The limit a wire form says. An unknown word is an `AuthSetupError`
        that names it and the way out."""
        words = str(wire.get("scope", "")).split()
        if not words:
            raise AuthSetupError(
                "the scope of a token has no mode",
                hint="Start it with read-only, no-delete or full.",
            )
        try:
            mode = Mode(words[0])
        except ValueError as error:
            raise AuthSetupError(
                f"{words[0]!r} is not a mode of a token",
                hint="Start the scope with read-only, no-delete or full.",
            ) from error
        types = tuple(right_types)
        rights = frozenset(resolve_right(word, types) for word in words[1:])
        listed = wire.get("collections")
        return cls(
            mode=mode,
            rights=rights,
            collections=None
            if listed is None
            else _MATCHERS.validate_python(listed),
        )

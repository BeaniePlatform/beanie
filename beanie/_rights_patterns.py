"""
The two matchers of collection names (Roman, 2026-12-10: "2 A"): `Name`
matches one collection, `Prefix` every collection that starts with its text.
They are small frozen typed objects, not a dialect of text: a star or a
question mark is an ordinary character. At the edge (a config file, a stored
role, a token) they are `{"name": "Customer"}` and `{"prefix": "Order"}`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(frozen=True, extra="forbid")
NonEmptyStr = Annotated[str, Field(min_length=1)]


class Name(BaseModel):
    """One collection, by its exact name."""

    model_config = _CONFIG

    name: str = Field(min_length=1)

    def __init__(self, name: str | None = None, /, **fields: Any) -> None:
        super().__init__(**({} if name is None else {"name": name}), **fields)

    def matches(self, collection: str) -> bool:
        return collection == self.name

    def meets(self, other: Name | Prefix) -> bool:
        """Whether a collection can be matched by both."""
        return other.matches(self.name)

    def covers(self, other: Name | Prefix) -> bool:
        """Whether every collection `other` matches is matched by this one."""
        return isinstance(other, Name) and other.name == self.name


class Prefix(BaseModel):
    """Every collection whose name starts with this text."""

    model_config = _CONFIG

    prefix: str = Field(min_length=1)

    def __init__(self, prefix: str | None = None, /, **fields: Any) -> None:
        super().__init__(
            **({} if prefix is None else {"prefix": prefix}), **fields
        )

    def matches(self, collection: str) -> bool:
        return collection.startswith(self.prefix)

    def meets(self, other: Name | Prefix) -> bool:
        """Whether a collection can be matched by both."""
        if isinstance(other, Name):
            return self.matches(other.name)
        return other.prefix.startswith(self.prefix) or self.prefix.startswith(
            other.prefix
        )

    def covers(self, other: Name | Prefix) -> bool:
        """Whether every collection `other` matches is matched by this one."""
        text = other.name if isinstance(other, Name) else other.prefix
        return text.startswith(self.prefix)


Matcher = Name | Prefix


def matchers_from(
    names: Sequence[str], prefixes: Sequence[str]
) -> tuple[Matcher, ...]:
    """Build typed `Name` and `Prefix` matchers from name and prefix lists."""
    return (
        *(Name(name) for name in names),
        *(Prefix(prefix) for prefix in prefixes),
    )


def matches_any(matchers: tuple[Matcher, ...], collection: str) -> bool:
    """Whether one of the matchers holds the collection."""
    return any(matcher.matches(collection) for matcher in matchers)


def unmatched_matchers(
    matchers: Iterable[Matcher], known: Iterable[str]
) -> list[Matcher]:
    """Return matchers that match none of `known`."""
    names = tuple(known)
    return [
        matcher
        for matcher in matchers
        if not any(matcher.matches(name) for name in names)
    ]


UNMATCHED_COLLECTION_NOTE = (
    "matches no collection now; it does nothing until one appears."
)


def unmatched_matcher_warnings(
    matchers: Iterable[Matcher], known: Iterable[str]
) -> list[str]:
    """Warnings for collection matchers that match none of `known`."""
    return [
        f"{matcher} {UNMATCHED_COLLECTION_NOTE}"
        for matcher in unmatched_matchers(matchers, known)
    ]

"""
Who is asking: one object for the panel, the MCP, the assistant and the
journal. A rule function and a right check receive a `Principal`.

A person is their roles (Role objects) and, when they came in through a token,
the `TokenLimit` of that token. What they may do is `Principal.effective`, the
one merge of `effective()`; nothing here evaluates a right itself.

It holds the name of a token, never the token, and its repr shows no secret.
It is the same person whatever the way in: the id of a session or of a token
is not part of who they are.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from functools import cached_property
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from beanie._hash import stable_hash
from beanie.auth import ADMINISTRATOR, Role, TokenLimit
from beanie.exceptions import AccessError
from beanie.platform.access._role import Effective, effective

# how the person came in
COOKIE = "cookie"
TOKEN = "token"
SITE = "site"
LOCAL = "local"

PANEL = "panel"
MCP = "mcp"
ASSISTANT = "assistant"


class Principal(BaseModel):
    """Who is asking. Frozen; two principals are the same person when the
    fields that say who they are are equal (`source`, `token`, `entered` and
    `key` are how they came in, not who they are)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    user_id: str | None = None
    roles: tuple[Role, ...] = ()
    limit: TokenLimit | None = None
    # how the person came in and through which token: not part of who they
    # are, so the same person is equal whatever the way in
    source: str = PANEL
    token: str | None = None  # the NAME, never the secret
    local: bool = False
    entered: str = COOKIE
    # the collections whose models hold no sensitive field, the one index the
    # caller owns (what `Collections.NON_SENSITIVE` reaches)
    non_sensitive: frozenset[str] = frozenset()
    # changes whenever anything that decides the policy changes; a hash, so
    # it is safe to show, and not part of who the person is
    key: str = Field(default="", repr=False)
    # the key of what the process keeps for this browser (chats, provider
    # keys), or a host site's session id before the panel derives from it:
    # never shown in repr and not part of who the person is
    session: str | None = Field(default=None, repr=False)

    def model_post_init(self, __context: Any) -> None:
        if not self.name.strip():
            raise AccessError(
                f"the name of a Principal is a text that is not empty, got {self.name!r}",
                hint='Pass the name of the person as a text, for example Principal(name="ann").',
            )
        if self.user_id is not None and not self.user_id.strip():
            raise AccessError(
                f"the user_id of Principal {self.name!r} is a text that is not empty, got {self.user_id!r}",
                hint='Pass a stable user_id, for example Principal(name="pat", user_id="u-123").',
            )
        if self.session is not None and not self.session.strip():
            raise AccessError(
                f"the session of Principal {self.name!r} is a text that is not empty, got {self.session!r}",
                hint="Pass the id of the session of your site, or leave session out.",
            )

    @classmethod
    def of(
        cls,
        name: str,
        roles: Iterable[Role],
        *,
        limit: TokenLimit | None = None,
        non_sensitive: frozenset[str] = frozenset(),
        source: str = PANEL,
        entered: str = COOKIE,
        token: str | None = None,
        token_id: str | None = None,
        user_id: str | None = None,
        session: str | None = None,
    ) -> Principal:
        """The person with these roles (and the limit of the token they came
        in through); the ONE place that builds a `Principal`."""
        found = tuple(roles)
        return cls(
            name=name,
            user_id=user_id,
            roles=found,
            limit=limit,
            source=source,
            token=token,
            entered=entered,
            non_sensitive=non_sensitive,
            key=stable_hash(name, found, limit, source, entered, token_id),
            session=session,
        )

    def _who(self) -> tuple[object, ...]:
        return (self.name, self.user_id, self.roles, self.limit, self.local)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Principal):
            return NotImplemented
        return self._who() == other._who()

    def __hash__(self) -> int:
        return hash(self._who())

    def model_copy(
        self, *, update: Mapping[str, Any] | None = None, deep: bool = False
    ) -> Principal:
        """A copy with some fields changed, checked as when it is built."""
        fields = {
            name: getattr(self, name) for name in type(self).model_fields
        }
        return type(self).model_validate(
            {**fields, **(update or {})}, from_attributes=False
        )

    def as_assistant(self) -> Principal:
        """The same person, asking through the assistant."""
        return self.model_copy(update={"source": ASSISTANT})

    @classmethod
    def owner(cls, source: str = PANEL) -> Principal:
        """The implicit owner of the local mode: nobody else is there."""
        found = cls.of(
            "owner",
            [ADMINISTRATOR],
            source=source,
            entered=LOCAL,
            user_id=None,
        )
        return found.model_copy(update={"local": True})

    # ------------------------------------------------------------- reading

    @cached_property
    def effective(self) -> Effective:
        """What the roles and the limit give, merged once (`effective()`)."""
        return effective(
            self.roles,
            limit=self.limit,
            non_sensitive=self.non_sensitive,
            token=self.entered == TOKEN or self.limit is not None,
        )

    @property
    def person_key(self) -> str:
        """The one key of a person for everything kept for them (saved
        queries, keys, chats, notebooks, the journal): their id, which no
        rename changes; the name only for a principal that has no id."""
        return str(self.user_id or self.name)

    @property
    def administrator(self) -> bool:
        """The built-in administrator, through a session only: a token is
        never an administrator, even when it carries no limit."""
        return (
            self.effective.administrator
            and self.entered != TOKEN
            and self.limit is None
        )

    def holds(self, right: StrEnum, collection: str | None = None) -> bool:
        """Whether the person holds a right, on a collection when one is
        given (`Effective.holds`)."""
        return self.effective.holds(right, collection)

    def __str__(self) -> str:
        return f"{self.name} ({self.source})"


def holds(
    principal: Principal, right: StrEnum, collection: str | None = None
) -> bool:
    """Whether the person holds a right, for a collection when one is
    given."""
    return principal.holds(right, collection)


__all__ = ["ASSISTANT", "MCP", "PANEL", "Principal", "holds"]

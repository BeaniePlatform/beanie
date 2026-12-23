"""
Roles and rights of `Auth` (Roman, 2026-12-10: "this is ok").

A role is a name and a set of opaque right names, the members of a `StrEnum`.
There is no inherits, no deny and no pattern: a person holds a right when a
role of theirs lists that member. What a right means (which collections, which
mode) is the business of the application, see `beanie.platform.access.AccessRole`.
The one built-in role is `ADMINISTRATOR`: a person who holds that object may
do everything, and nothing else makes a person an administrator.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from beanie.auth._models import User
from beanie.auth._result import AuthResult
from beanie.auth._right_names import Authority, RightRegistry
from beanie.auth._tokens import ACCESS, API
from beanie.exceptions import AuthSetupError, RoleDefinitionError, UsageError

if TYPE_CHECKING:
    from beanie.auth._token_limit import TokenLimit

Rule = Callable[[Any, Any], "bool | Awaitable[bool]"]
_NO_OBJECT: Any = object()
_TOKEN_METHODS = frozenset({API, ACCESS, "jwt"})


class Role(BaseModel):
    """What a person may do, by name: the rights are members of a `StrEnum`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    rights: frozenset[StrEnum] = frozenset()
    description: str = ""


ADMINISTRATOR = Role(
    name="admin",
    rights=frozenset({Authority.ADMINISTER}),
    description="May do everything. The only built-in role.",
)


class Authorizer(Protocol):
    """Anything that can say yes or no. Plug your own into `Auth`."""

    def can(self, subject: Any, right: StrEnum, obj: Any = None) -> bool: ...

    def is_administrator(self, subject: Any) -> bool: ...


def check_authorizer(authorizer: object) -> None:
    """Refuse an authorizer without `can` or `is_administrator`."""
    for method, signature in (
        ("can", "can(self, subject, right, obj=None) -> bool"),
        ("is_administrator", "is_administrator(self, subject) -> bool"),
    ):
        if not callable(getattr(authorizer, method, None)):
            raise AuthSetupError(
                f"{type(authorizer).__name__}: it needs a method `{method}`",
                hint=f"Add `def {signature}` (a misspelled name is the same "
                "as none).",
            )


def split(
    subject: User | AuthResult[Any],
) -> tuple[User, TokenLimit | None]:
    if isinstance(subject, AuthResult):
        return subject.user, subject.limit
    return subject, None


def _is_token(subject: Any) -> bool:
    return isinstance(subject, AuthResult) and (
        subject.limit is not None or subject.method in _TOKEN_METHODS
    )


class RoleBased:
    """The built-in authorizer: roles, the limit of a token, rules on the
    object. A right is held by its exact name."""

    def __init__(
        self,
        roles: Mapping[str, Role],
        rules: Mapping[StrEnum, Rule],
        registry: RightRegistry,
    ) -> None:
        self.roles = roles
        self.rules = rules
        self.registry = registry

    def is_administrator(self, subject: Any) -> bool:
        if _is_token(subject):
            return False
        user, _ = split(subject)
        return user.is_active and any(
            self.roles.get(name) is ADMINISTRATOR for name in user.roles
        )

    def _allowed(self, subject: Any, right: StrEnum) -> bool:
        user, limit = split(subject)
        if not user.is_active:
            return False
        if limit is not None and right not in limit.rights:
            return False
        if _is_token(subject) and right is Authority.ADMINISTER:
            return False
        if self.is_administrator(user):
            return True
        return any(
            right in role.rights
            for name in user.roles
            if (role := self.roles.get(name)) is not None
        )

    def _rule_for(self, right: StrEnum, obj: Any) -> Rule | None:
        rule = self.rules.get(right)
        if rule is None or obj is _NO_OBJECT:
            return None
        if obj is None:
            raise UsageError(
                f"can() received obj=None for right {right.value!r}, which "
                "has an object rule",
                hint="Pass the object to check against the rule, or omit obj "
                "to check the role only (if a lookup returned None, treat "
                "the resource as not found).",
            )
        return rule

    def can(
        self, subject: Any, right: StrEnum, obj: Any = _NO_OBJECT
    ) -> bool:
        self.registry.check(right)
        if not self._allowed(subject, right):
            return False
        rule = self._rule_for(right, obj)
        if rule is None:
            return True
        result = rule(split(subject)[0], obj)
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise RoleDefinitionError(
                "a rule is async, use 'await auth.acan(...)' instead",
                hint="Call await auth.acan(...) instead of auth.can(...) when a rule is async.",
            )
        return bool(result)

    async def acan(
        self, subject: Any, right: StrEnum, obj: Any = _NO_OBJECT
    ) -> bool:
        self.registry.check(right)
        if not self._allowed(subject, right):
            return False
        rule = self._rule_for(right, obj)
        if rule is None:
            return True
        result = rule(split(subject)[0], obj)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)

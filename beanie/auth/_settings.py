"""
The settings groups of `Auth(...)`: five small objects and `secrets`. Each
group is a frozen pydantic model with sensible defaults, so
`Auth(user_model=User)` needs nothing else.

    Auth(
        user_model=User,
        secrets=Secrets(current=...),
        tokens=TokenSettings(policies={"web": Session()}, jwt=JWTConfig(...)),
        social=SocialSettings(authenticators=[Google(...)]),
        rights=RightsSettings(role_model=Role),
        hooks=Hooks(on_login=audit),
        links=LinkSettings(reset_ttl=timedelta(minutes=30)),
    )
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict

from beanie.auth._backends import Backend
from beanie.auth._jwt import JWTConfig
from beanie.auth._models import (
    Identifier,
    RevokedJWT,
    SocialAccount,
    StoredRole,
    UsedLogoutToken,
    User,
)
from beanie.auth._permissions import Role, Rule
from beanie.auth._social import Authenticator, LinkPolicy, ProviderIdentity
from beanie.auth._tokens import Policy
from beanie.auth._wire_names import CookieName
from beanie.exceptions import AuthSetupError

UserT = TypeVar("UserT", bound=User)
Hook = Callable[[UserT], Awaitable[None] | None]

# The objects the user builds (a policy, a backend, a provider, a role) check
# themselves where they are made, or `Auth` checks them when it is built;
# pydantic only keeps them. A type checker sees the real type, pydantic `Any`.
if TYPE_CHECKING:
    _Policies = Mapping[str, Policy] | None
    _JWT = JWTConfig | None
    _Backends = Sequence[Backend] | None
    _Authenticators = Sequence[Authenticator]
    _LinkPolicy = LinkPolicy | None
    _Roles = Sequence[Role] | None
    _Rules = Mapping[StrEnum, Rule] | None
else:
    _Policies = _JWT = _Backends = _Authenticators = _LinkPolicy = Any
    _Roles = _Rules = Any


class _Group(BaseModel):
    """A group of settings: keyword fields only, frozen, no unknown name."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", arbitrary_types_allowed=True
    )


class TokenSettings(_Group):
    """How a login becomes a credential and how a request shows it."""

    # the named ways to log in; None: web (session), api (bearer) and
    # mobile (access and refresh)
    policies: _Policies = None
    # the prefix of each token kind, for the kinds that should not be `bna_`...
    prefixes: Mapping[str, str] | None = None
    cookie_name: str = CookieName.SESSION.value
    jwt: _JWT = None
    jwt_revoked_model: type[RevokedJWT] | None = None
    # what finds the credential in a request; None: the cookie, then a bearer
    backends: _Backends = None


class LinkSettings(_Group, Generic[UserT]):
    """The links of a reset and of a verification."""

    reset_ttl: timedelta = timedelta(hours=1)
    verify_ttl: timedelta = timedelta(days=3)
    on_reset_requested: (
        Callable[[UserT, str], Awaitable[None] | None] | None
    ) = None
    on_verify_requested: (
        Callable[[UserT, Identifier, str], Awaitable[None] | None] | None
    ) = None


class Hooks(_Group, Generic[UserT]):
    """What the application wants to know when something happened."""

    on_registered: Hook[UserT] | None = None
    on_login: Hook[UserT] | None = None
    on_provider_email_changed: (
        Callable[[UserT, str | None, str | None], Awaitable[None] | None]
        | None
    ) = None


class SocialSettings(_Group):
    """Login through a provider (Google, GitHub, an OIDC server...)."""

    social_model: type[SocialAccount] = SocialAccount
    logout_jti_model: type[UsedLogoutToken] | None = None
    authenticators: _Authenticators = ()
    link_policy: _LinkPolicy = None
    social_fields: Callable[[ProviderIdentity], Mapping[str, Any]] | None = (
        None
    )


class RightsSettings(_Group):
    """The roles and the rules of the built-in authorizer: the roles in code
    (each knows its name), the rules keyed by the right they guard."""

    role_model: type[StoredRole] | None = None
    roles: _Roles = None
    rules: _Rules = None
    roles_ttl: timedelta = timedelta(seconds=30)


def check_group(value: Any, kind: type, name: str) -> None:
    """`Auth` is not a model, so it checks the class of a group itself."""
    if value is not None and not isinstance(value, kind):
        raise AuthSetupError(
            f"{name}= must be a {kind.__name__}, not {type(value).__name__}",
            hint=f"Write Auth({name}={kind.__name__}(...)).",
        )

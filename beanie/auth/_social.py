"""
Login with a provider (Google, GitHub, any OIDC): the part that does not
depend on the provider. A provider module does the round trip (the redirect,
the state, the code) and gives back who the person is, a `ProviderIdentity`.
`Auth` then finds the user, links to an existing one or makes a new one, by a
policy you set.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from beanie.auth._permissions import Role
from beanie.exceptions import AuthSetupError, OAuthError, OAuthSetupError

MAX_GROUPS = 500  # entries of a groups claim we accept
MAX_GROUP_NAME = 256  # characters of one group name


class RoleSync(BaseModel):
    """
    What the groups of a verified token say about roles. `managed` are the
    roles the group map can give (the values of the map): only these are ever
    changed by a login. `granted` are the managed roles the person has now.
    With `keep_last_administrator` a sync never takes the administrator role
    from the last administrator who can sign in; it is off unless the owner
    of the accounts asks for it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    managed: frozenset[str]
    granted: frozenset[str]
    keep_last_administrator: bool = False


def check_link_by_email(
    value: object,
    *,
    error_cls: type[AuthSetupError] = OAuthSetupError,
) -> bool | None:
    """Validate an optional per-provider `link_by_email` override."""
    if value is not None and not isinstance(value, bool):
        raise error_cls(
            f"link_by_email must be True, False, or None, not {value!r}",
            hint="Pass link_by_email=True, link_by_email=False, or omit it to inherit Auth's LinkPolicy.",
        )
    return value


def check_group_roles(
    roles: object,
    claim: object,
    *,
    error_cls: type[AuthSetupError] = OAuthSetupError,
) -> dict[str, Role]:
    """The map {group: Role} of a provider setting, checked and copied. The
    values are `Role` objects (`ADMINISTRATOR`, your own), never names."""
    if (
        not isinstance(roles, Mapping)
        or not roles
        or not all(isinstance(g, str) and g for g in roles)
    ):
        raise error_cls(
            "group_roles is a map of group name to Role object, for example "
            'group_roles={"admins": ADMINISTRATOR}',
            hint='Pass a non-empty mapping of group names to Role objects, for example group_roles={"admins": ADMINISTRATOR}.',
        )
    for group, role in roles.items():
        if not isinstance(role, Role):
            raise error_cls(
                f"group_roles gives the group {group!r} the value {role!r}: "
                "a role is a Role object, not a name",
                hint="Write group_roles={...: ADMINISTRATOR} or give your "
                "own Role(name=..., rights={...}).",
            )
    if not isinstance(claim, str) or not claim:
        raise error_cls(
            'groups_claim is the name of the claim, for example "groups"',
            hint='Pass a non-empty string for groups_claim, for example groups_claim="groups".',
        )
    return dict(roles)


def read_group_roles(
    claims: Mapping[str, Any],
    claim: str,
    roles: Mapping[str, Role],
    *,
    keep_last_administrator: bool = False,
) -> RoleSync:
    """
    Read the groups of the claims of a verified token. Fails closed: a
    missing claim grants nothing (and the managed roles are taken away), a
    claim that is not a list of text, a list over the size cap, and the
    marker of an overage (Entra sends `_claim_names` instead of the list over
    200 groups) are errors, never a guess. Names are compared exactly.
    """
    managed = frozenset(role.name for role in roles.values())
    marker = claims.get("_claim_names")
    if isinstance(marker, Mapping) and claim in marker:
        raise OAuthError(
            "provider_error",
            f"the token has more groups than it can carry (the claim "
            f"{claim!r} is sent as a reference): reduce the groups of the "
            "application at the provider or assign the application only the "
            "groups it needs",
            hint="Reduce the groups assigned to this application at the provider so they fit directly in the token.",
        )
    if claim not in claims:
        return RoleSync(
            managed=managed,
            granted=frozenset(),
            keep_last_administrator=keep_last_administrator,
        )
    value = claims[claim]
    if not isinstance(value, list) or not all(
        isinstance(g, str) for g in value
    ):
        raise OAuthError(
            "provider_error",
            f"the claim {claim!r} is not a list of text",
            hint=f"Configure the provider to send the {claim!r} claim as a JSON list of strings.",
        )
    if len(value) > MAX_GROUPS:
        raise OAuthError(
            "provider_error",
            f"the claim {claim!r} has more than {MAX_GROUPS} groups",
            hint=f"Assign at most {MAX_GROUPS} groups to the user for this application.",
        )
    if any(len(g) > MAX_GROUP_NAME for g in value):
        raise OAuthError(
            "provider_error",
            f"a group name in {claim!r} is longer than {MAX_GROUP_NAME}",
            hint=f"Use group names of at most {MAX_GROUP_NAME} characters in the {claim!r} claim.",
        )
    return RoleSync(
        managed=managed,
        granted=frozenset(roles[g].name for g in value if g in roles),
        keep_last_administrator=keep_last_administrator,
    )


class ProviderIdentity(BaseModel):
    """Who the provider says this is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str  # "google", "github", ...
    subject: str  # the id the provider gives, stable for this person
    email: str | None = None
    email_verified: bool = False
    name: str | None = None
    profile: dict[str, Any] = Field(default_factory=dict)  # a small snapshot
    # set only by a provider that has a group map; None leaves roles alone
    role_sync: RoleSync | None = None
    # how the provider says the person was proved (`amr` of the token, RFC
    # 8176): counts for the local second factor only when the provider
    # explicitly configures `Assurance(factors=2)` and is already linked
    amr: tuple[str, ...] = ()
    # the id of the session at the provider (`sid` of the id_token): a
    # back-channel logout names it
    sid: str | None = None


class Authenticator(Protocol):
    """
    A provider. `identify` checks a proof and says who it is, or None.

    `redirect` says that the provider starts a redirect login (it has `start`,
    which a provider without the marker never gets called for),
    `logout` that it reads a back-channel logout token (it has
    `logout_request`). Both are checked when `Auth` is built: a method without
    its marker, or a marker without its method, is an error with a hint.
    """

    name: str

    @property
    def redirect(self) -> bool: ...

    @property
    def logout(self) -> bool: ...

    async def start(self, redirect_uri: str) -> Any: ...

    async def identify(self, proof: Any) -> ProviderIdentity | None: ...


def _bad(provider: object, what: str, hint: str) -> AuthSetupError:
    return AuthSetupError(f"{type(provider).__name__}: {what}", hint=hint)


def check_authenticators(providers: Iterable[object]) -> None:
    """Refuse an incomplete provider when `Auth` is built."""
    seen: set[str] = set()
    for provider in providers:
        name = getattr(provider, "name", None)
        if not isinstance(name, str) or not name:
            raise _bad(
                provider,
                "it needs `name`, a non-empty text",
                "Add `name = 'mycompany'` to the provider.",
            )
        if not callable(getattr(provider, "identify", None)):
            raise _bad(
                provider,
                "it needs an async method `identify(proof)`",
                "Add `async def identify(self, proof)`.",
            )
        if name in seen:
            raise _bad(
                provider,
                f"the name {name!r} is used by two providers",
                "Give each provider its own name.",
            )
        seen.add(name)
        for marker, method in (
            ("redirect", "start"),
            ("logout", "logout_request"),
        ):
            declared = getattr(provider, marker, None)
            has = callable(getattr(provider, method, None))
            if declared is None and not has:
                continue
            if not isinstance(declared, bool):
                raise _bad(
                    provider,
                    f"`{marker}` must be True or False"
                    + (f", the provider has `{method}`" if has else ""),
                    f"Add `{marker} = True` to the provider.",
                )
            if declared and not has:
                raise _bad(
                    provider,
                    f"`{marker}` is True and there is no method `{method}`",
                    f"Add `async def {method}(...)`, or set `{marker} = False`.",
                )
        override = getattr(provider, "link_by_email", None)
        if override is not None and not isinstance(override, bool):
            raise _bad(
                provider,
                f"`link_by_email` must be True, False, or None, not {override!r}",
                "Set `link_by_email = True`, `link_by_email = False`, or `None`.",
            )


class LinkPolicy(BaseModel):
    """What to do with a provider identity that has no account yet."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # make a new user. Off until the application says so: a provider that
    # anyone can sign up with would otherwise give everyone an account.
    create: bool = False
    # attach it to an existing user if both verified the same e-mail. Off
    # until the application says so: an e-mail address that changes hands
    # would otherwise carry the account with it.
    link_by_email: bool = False

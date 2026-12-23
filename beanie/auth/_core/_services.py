"""
What the code outside the core of `Auth` (access, admin, OAuth, the second
step, the importer, the adapters) may ask of an `Auth`: plain functions, each
of which calls the private method that belongs to it. Nothing here is public:
there is one place to look when a private method of `Auth` changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth._models import Identifier, SocialAccount, User
from beanie.auth._secrets import Secrets
from beanie.auth._social import ProviderIdentity


async def refresh_roles(auth: Any) -> None:
    """Load the stored roles again when they are older than `roles_ttl`."""
    await auth._refresh_roles()


async def revoke_where(auth: Any, query: dict[str, Any]) -> int:
    """End the live token rows that match; how many ended."""
    return int(await auth._revoke_where(query))


async def end_provider_logins(auth: Any, query: dict[str, Any]) -> int:
    """End the stored tokens and, with the deny list, the JWT families of
    provider logins that match; returns how many token rows ended."""
    return int(await auth._end_provider_logins(query))


def second_factor(auth: Any) -> Any:
    """The gate of the second factor (`MFA`), or None."""
    return auth._second_factor


async def provider_second_factor(
    auth: Any,
    provider: object,
    user: User,
    identity: ProviderIdentity,
    policy: str,
) -> str | None:
    """Single-use second-factor proof for a provider login when the provider
    explicitly configures `Assurance(factors=2)`, the account is already
    linked to `user`, and `identity.amr` shows 2+ factors."""
    result: str | None = await auth._provider_second_factor(
        provider, user, identity, policy
    )
    return result


async def second_factor_required(auth: Any, user: Any) -> bool:
    """Whether `user` needs a second factor on `auth` (gate or realm)."""
    return bool(await auth._second_factor_required(user))


def set_second_factor(auth: Any, gate: Any) -> None:
    """Put the gate on `Auth.login`; `MFA(auth, ...)` does it."""
    auth._second_factor = gate


def prepare(
    auth: Any, identifiers: Mapping[str, str]
) -> list[tuple[str, str]]:
    """The identifiers in the form they are stored in, by the kinds of auth."""
    return list(auth._prepare(identifiers))


def now(auth: Any) -> datetime:
    """The time of the clock of `auth`."""
    return auth._now()


async def ask(auth: Any, result: Any) -> Any:
    """The answer of something that may or may not be awaitable."""
    return await auth._ask(result)


async def invalidate_jwts(auth: Any, user: User) -> None:
    """End the JWT access tokens issued before this second."""
    await auth._invalidate_jwts(user)


async def find_identifier(
    auth: Any, kind: str, value: str
) -> Identifier | None:
    """The identifier row of a prepared value, or None."""
    return await auth._identifier(kind, value)


async def insert_social(
    auth: Any, user: User, identity: ProviderIdentity
) -> SocialAccount:
    """Store a provider account for the user, without any policy check."""
    return await auth._insert_social(user, identity)


async def resolve_identity_unsynced(
    auth: Any, identity: ProviderIdentity
) -> Any:
    """The user of a provider identity under the link policy of `auth`; the
    managed roles and e-mail link are not written yet (the login that follows
    may refuse)."""
    return await auth._resolve(identity, None, link_after_login=True)


async def sync_roles_after_login(
    auth: Any, user: User, identity: ProviderIdentity, issued: Any
) -> None:
    """Persist any deferred e-mail link and write the managed roles of a
    provider login that `login` accepted; if the write fails, the login nobody
    received is ended."""
    await auth._sync_roles_after_login(user, identity, issued)


async def administrators_who_can_sign_in(
    auth: Any, *, excluding: Any = None, excluding_token_id: Any = None
) -> list[Any]:
    """The active administrators of `auth` who can sign in (a password, a
    linked provider account or an active token), without `excluding` or
    `excluding_token_id`."""
    return await auth._administrators_who_can_sign_in(
        excluding=excluding, excluding_token_id=excluding_token_id
    )


def pinned_database(auth: Any) -> AsyncDatabase[Any]:
    """The single database `auth` is pinned to."""
    return auth._pinned_database()


def secrets_of(auth: Any) -> Secrets:
    """The `Secrets` of `auth` (it must have them: `auth.can_sign`)."""
    return auth._signer.secrets


async def after_wrong_attempt(auth: Any, address: str | None) -> None:
    """Finish counting a failed attempt after `attempts_reserve`."""
    await auth._after_wrong_attempt(address)


async def release_address(auth: Any, address: str | None) -> None:
    """Return a reserved per-address attempt after a right credential."""
    await auth._release_address(address)


async def token_verdict(auth: Any, secret: str, kinds: Any) -> Any:
    """The principal of a valid token of these kinds, or the reason why not."""
    return await auth._token_verdict(secret, kinds)


async def jwt_verdict(auth: Any, token: str) -> Any:
    """The principal of a valid JWT of ours, or the reason why not."""
    return await auth._jwt_verdict(token)

"""Role sync concurrency: preserve unmanaged role edits and keep the last administrator."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Authenticator,
    Hooks,
    Identifier,
    Identifiers,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RoleSync,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
PASSWORD = "a long enough password"


class SyncMember(User):
    pass


class SyncIdentifier(Identifier):
    pass


class SyncToken(Token):
    pass


class SyncSocial(SocialAccount):
    pass


class StaticProvider:
    def __init__(self, sync: RoleSync, *, name: str = "idp") -> None:
        self.name = name
        self._sync = sync

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        if not isinstance(proof, str):
            return None
        return ProviderIdentity(
            provider=self.name,
            subject=proof,
            role_sync=self._sync,
        )


def make_auth(
    sync: RoleSync,
    *,
    provider_name: str = "idp",
    hooks: Hooks[SyncMember] | None = None,
) -> Auth[SyncMember]:
    return Auth(
        user_model=SyncMember,
        identifier_model=SyncIdentifier,
        token_model=SyncToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=lambda: START,
        social=SocialSettings(
            social_model=SyncSocial,
            authenticators=[
                cast(
                    Authenticator,
                    StaticProvider(sync, name=provider_name),
                )
            ],
            link_policy=LinkPolicy(create=False),
        ),
        tokens=TokenSettings(policies={"web": Session()}),
        hooks=hooks,
        mfa=MFARealm.disabled(),
    )


async def test_role_sync_preserves_concurrently_added_unmanaged_role() -> None:
    """An unmanaged role added concurrently during login_with is not overwritten by role sync."""
    sync = RoleSync(
        managed=frozenset({"dev", "lead"}),
        granted=frozenset({"lead"}),
    )

    async def add_unmanaged_role(user: SyncMember) -> None:
        collection = SyncMember.get_pymongo_collection()
        await collection.update_one(
            {"_id": user.id},
            {"$addToSet": {"roles": "ops"}},
        )

    auth = make_auth(sync, hooks=Hooks(on_login=add_unmanaged_role))
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await user.set({"roles": ["dev"]})
        await auth.link_account(
            user, ProviderIdentity(provider="idp", subject="sub-ann")
        )

        issued = await auth.login_with("idp", "sub-ann")
        assert issued is not None

        reloaded = await SyncMember.get(user.id)
        assert reloaded is not None
        assert set(reloaded.roles) == {"lead", "ops"}


async def test_concurrent_role_syncs_and_unmanaged_updates_do_not_clobber_each_other() -> (
    None
):
    """Concurrent disjoint role syncs and unmanaged updates preserve every update."""
    sync_a = RoleSync(
        managed=frozenset({"dev", "lead"}),
        granted=frozenset({"lead"}),
    )
    sync_b = RoleSync(
        managed=frozenset({"qa", "sre"}),
        granted=frozenset({"sre"}),
    )
    auth_a = make_auth(sync_a, provider_name="idp-a")
    auth_b = make_auth(sync_b, provider_name="idp-b")

    async with init(*auth_a.models):
        user = await auth_a.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await auth_a.link_account(
            user, ProviderIdentity(provider="idp-a", subject="sub-ann")
        )
        await auth_b.link_account(
            user, ProviderIdentity(provider="idp-b", subject="sub-ann")
        )
        collection = SyncMember.get_pymongo_collection()

        async def add_ops() -> None:
            await collection.update_one(
                {"_id": user.id}, {"$addToSet": {"roles": "ops"}}
            )

        for round_index in range(15):
            await user.set({"roles": ["dev", "qa"]})
            res_a, res_b, _ = await asyncio.gather(
                auth_a.login_with("idp-a", "sub-ann"),
                auth_b.login_with("idp-b", "sub-ann"),
                add_ops(),
            )
            assert res_a is not None
            assert res_b is not None

            reloaded = await SyncMember.get(user.id)
            assert reloaded is not None
            assert set(reloaded.roles) == {"lead", "sre", "ops"}, (
                f"round {round_index}: concurrent role updates clobbered each other "
                f"(roles={reloaded.roles})"
            )


async def test_concurrent_role_sync_keeps_at_least_one_administrator() -> None:
    """Two last administrators signing in concurrently never both lose the administrator role."""
    sync = RoleSync(
        managed=frozenset({ADMINISTRATOR.name}),
        granted=frozenset(),
        keep_last_administrator=True,
    )
    auth_a = make_auth(sync)
    auth_b = make_auth(sync)

    async with init(*auth_a.models):
        ann = await auth_a.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth_a.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        await auth_a.link_account(
            ann, ProviderIdentity(provider="idp", subject="sub-ann")
        )
        await auth_a.link_account(
            bob, ProviderIdentity(provider="idp", subject="sub-bob")
        )

        for round_index in range(15):
            await ann.set({"roles": [ADMINISTRATOR.name]})
            await bob.set({"roles": [ADMINISTRATOR.name]})

            results = await asyncio.gather(
                auth_a.login_with("idp", "sub-ann"),
                auth_b.login_with("idp", "sub-bob"),
            )
            assert all(r is not None for r in results)

            ann_after = await SyncMember.get(ann.id)
            bob_after = await SyncMember.get(bob.id)
            assert ann_after is not None
            assert bob_after is not None
            remaining = sum(
                ADMINISTRATOR.name in u.roles for u in (ann_after, bob_after)
            )
            assert remaining >= 1, (
                f"round {round_index}: both administrators lost admin role "
                f"(ann={ann_after.roles}, bob={bob_after.roles})"
            )


async def test_role_sync_keep_last_administrator_does_not_promote_non_admin() -> (
    None
):
    """keep_last_administrator never grants administrator to a non-admin when none exist."""
    sync = RoleSync(
        managed=frozenset({ADMINISTRATOR.name}),
        granted=frozenset(),
        keep_last_administrator=True,
    )
    auth = make_auth(sync)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "viewer@example.com"}, password=PASSWORD
        )
        await auth.link_account(
            user, ProviderIdentity(provider="idp", subject="sub-viewer")
        )
        issued = await auth.login_with("idp", "sub-viewer")
        assert issued is not None
        reloaded = await SyncMember.get(user.id)
        assert reloaded is not None
        assert ADMINISTRATOR.name not in reloaded.roles

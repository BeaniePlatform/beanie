"""LinkPolicy explicit opt-in, provider identity resolution, and recent presence."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from beanie.auth import (
    Auth,
    AuthResult,
    Identifier,
    Identifiers,
    LinkPolicy,
    MFARealm,
    ProviderIdentity,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.external import Create
from beanie.exceptions import AuthSetupError, IdentityConflictError
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
PASSWORD = "a long password"


class PolicyMember(User):
    pass


class PolicyIdentifier(Identifier):
    pass


class PolicyToken(Token):
    pass


class PolicySocial(SocialAccount):
    pass


class FakeProvider:
    def __init__(
        self, name: str = "google", *, link_by_email: Any = None
    ) -> None:
        self.name = name
        self.link_by_email = link_by_email
        self.known: dict[str, ProviderIdentity] = {}

    def add(self, code: str, **fields: Any) -> None:
        values: dict[str, Any] = {"provider": self.name, "subject": code}
        self.known[code] = ProviderIdentity(**{**values, **fields})

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        await asyncio.sleep(0)
        return self.known.get(proof)


class MinimalProvider:
    """Custom authenticator that omits the optional link_by_email attribute."""

    def __init__(self, name: str = "minimal") -> None:
        self.name = name
        self.known: dict[str, ProviderIdentity] = {}

    def add(self, code: str, **fields: Any) -> None:
        values: dict[str, Any] = {"provider": self.name, "subject": code}
        self.known[code] = ProviderIdentity(**{**values, **fields})

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        await asyncio.sleep(0)
        return self.known.get(proof)


def make_auth(
    provider: Any = None,
    *,
    link_policy: LinkPolicy | None = None,
) -> Auth[PolicyMember]:
    if provider is None:
        authenticators: list[Any] = []
    elif isinstance(provider, list):
        authenticators = provider
    else:
        authenticators = [provider]
    return Auth(
        user_model=PolicyMember,
        identifier_model=PolicyIdentifier,
        token_model=PolicyToken,
        identifiers=[Identifiers.email()],
        social=SocialSettings(
            social_model=PolicySocial,
            authenticators=authenticators,
            link_policy=link_policy,
        ),
        tokens=TokenSettings(policies={"web": Session()}),
        mfa=MFARealm.disabled(),
    )


async def verify_email(user: PolicyMember) -> None:
    row = await PolicyIdentifier.find_one({"user_id": user.id})
    assert row is not None
    await row.set({PolicyIdentifier.verified_at: START})


async def test_create_is_switched_on_by_name() -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        provider = FakeProvider("google")
        provider.add("g-1", email="ann@example.com", email_verified=True)
        auth = make_auth(provider, link_policy=LinkPolicy(create=True))
        assert await auth.login_with("google", "g-1") is not None
        assert await PolicyMember.find_all().count() == 1


async def test_link_by_email_is_switched_on_by_name() -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        provider = FakeProvider("google")
        provider.add("g-1", email="ann@example.com", email_verified=True)
        auth = make_auth(provider, link_policy=LinkPolicy(link_by_email=True))
        local = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(local)
        assert await auth.login_with("google", "g-1") is not None
        assert await PolicyMember.find_all().count() == 1
        assert await PolicySocial.find_all().count() == 1


async def test_a_known_account_still_logs_in_with_strict_policy() -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        provider = FakeProvider("google")
        provider.add("g-1", email="ann@example.com", email_verified=True)
        open_door = make_auth(provider, link_policy=LinkPolicy(create=True))
        assert await open_door.login_with("google", "g-1") is not None
        strict = make_auth(
            provider,
            link_policy=LinkPolicy(create=False, link_by_email=False),
        )
        assert await strict.login_with("google", "g-1") is not None
        assert await PolicyMember.find_all().count() == 1


@pytest.mark.parametrize(
    "mapping_policy,auth_policy",
    [
        pytest.param(None, LinkPolicy(create=True), id="auth-policy"),
        pytest.param(
            LinkPolicy(create=True),
            LinkPolicy(create=False, link_by_email=False),
            id="mapping-policy",
        ),
    ],
)
async def test_create_resolves_a_new_user_with_an_explicit_opt_in(
    mapping_policy: LinkPolicy | None, auth_policy: LinkPolicy | None
) -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        mapping = Create("company", policy=mapping_policy)
        identity = ProviderIdentity(
            provider=mapping.provider,
            subject="new-member",
            email="new-member@example.test",
            email_verified=True,
        )
        auth = make_auth(link_policy=auth_policy)
        user = await auth.resolve_identity(identity, policy=mapping.policy)
        assert user is not None
        assert await PolicyMember.find_all().count() == 1
        accounts = await auth.social_accounts(user)
        assert [(a.provider, a.subject) for a in accounts] == [
            ("company", "new-member")
        ]


async def test_recent_login_confirms_passwordless_account_presence() -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        auth = make_auth()
        user = await auth.register(
            identifiers={"email": "member@example.test"}
        )
        await auth.login(user)
        saved_user = await PolicyMember.get(user.id)
        assert saved_user is not None
        assert saved_user.password_hash is None
        assert saved_user.last_login is not None
        token_row = await PolicyToken.find_one({"user_id": saved_user.id})
        assert token_row is not None
        principal = AuthResult(
            user=saved_user, token=token_row, method="session"
        )
        await auth.confirm_presence(saved_user, None, principal=principal)


def test_the_defaults_of_the_policy_are_off() -> None:
    policy = LinkPolicy()
    assert policy.create is False
    assert policy.link_by_email is False
    with pytest.raises(ValidationError):
        LinkPolicy(**{"require_local_verified": False})


async def test_an_unknown_person_makes_no_user_by_default() -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        provider = FakeProvider("google")
        provider.add("g-1", email="ann@example.com", email_verified=True)
        auth = make_auth(provider)
        assert await auth.login_with("google", "g-1") is None
        assert await PolicyMember.find_all().count() == 0
        assert await PolicySocial.find_all().count() == 0


async def test_a_verified_e_mail_links_nothing_by_default() -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        provider = FakeProvider("google")
        provider.add("g-1", email="ann@example.com", email_verified=True)
        auth = make_auth(provider)
        local = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(local)
        assert await auth.login_with("google", "g-1") is None
        assert await PolicySocial.find_all().count() == 0
        assert await PolicyMember.find_all().count() == 1


@pytest.mark.parametrize(
    "mapping_policy,auth_policy",
    [
        pytest.param(None, None, id="default"),
        pytest.param(
            LinkPolicy(), LinkPolicy(create=True), id="explicit-denial"
        ),
    ],
)
async def test_create_policy_refuses_a_new_identity_by_default(
    mapping_policy: LinkPolicy | None, auth_policy: LinkPolicy | None
) -> None:
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        mapping = Create("company", policy=mapping_policy)
        identity = ProviderIdentity(
            provider=mapping.provider,
            subject="new-member",
            email="new-member@example.test",
            email_verified=True,
        )
        auth = make_auth(link_policy=auth_policy)
        assert (
            await auth.resolve_identity(identity, policy=mapping.policy)
            is None
        )
        assert await PolicyMember.find_all().count() == 0
        assert await PolicyIdentifier.find_all().count() == 0
        assert await PolicySocial.find_all().count() == 0


async def test_provider_link_by_email_false_blocks_auto_link_when_policy_allows() -> (
    None
):
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        corp = FakeProvider("corp", link_by_email=None)
        corp.add("c-1", email="ann@example.com", email_verified=True)
        partner = FakeProvider("partner", link_by_email=False)
        partner.add("p-1", email="ann@example.com", email_verified=True)
        partner.add("p-unv", email="bob@example.com", email_verified=True)
        auth = make_auth(
            [corp, partner], link_policy=LinkPolicy(link_by_email=True)
        )
        local = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(local)
        unverified = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )

        # Verified local account is not auto-linked by partner
        assert await auth.login_with("partner", "p-1") is None
        assert await PolicySocial.find_all().count() == 0

        # Unverified local account returns None (must not raise IdentityConflictError)
        assert await auth.login_with("partner", "p-unv") is None
        assert await auth.social_accounts(unverified) == []

        # Already-linked SocialAccount on link_by_email=False provider still logs in
        await auth.link_account(
            unverified,
            ProviderIdentity(
                provider="partner",
                subject="p-unv",
                email="bob@example.com",
                email_verified=True,
            ),
        )
        assert await auth.login_with("partner", "p-unv") is not None

        # Corporate provider (link_by_email=None) inherits LinkPolicy(link_by_email=True)
        assert await auth.login_with("corp", "c-1") is not None
        linked = await auth.social_accounts(local)
        assert [(a.provider, a.subject) for a in linked] == [("corp", "c-1")]


async def test_provider_link_by_email_true_overrides_policy_false_and_requires_verified_emails() -> (
    None
):
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        trusted = FakeProvider("trusted", link_by_email=True)
        trusted.add(
            "t-unv-local", email="bob@example.com", email_verified=True
        )
        trusted.add(
            "t-unv-provider", email="ann@example.com", email_verified=False
        )
        trusted.add("t-ver", email="ann@example.com", email_verified=True)
        auth = make_auth(trusted, link_policy=LinkPolicy(link_by_email=False))

        # Unverified local account still raises IdentityConflictError
        unverified = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        with pytest.raises(IdentityConflictError) as caught:
            await auth.login_with("trusted", "t-unv-local")
        assert "not verified" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "verify" in caught.value.beanie_hint.lower()
        assert await auth.social_accounts(unverified) == []

        # Unverified provider email must NOT link even when provider has link_by_email=True
        verified = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(verified)
        assert await auth.login_with("trusted", "t-unv-provider") is None
        assert await auth.social_accounts(verified) == []

        # Verified provider email + verified local account links cleanly
        assert await auth.login_with("trusted", "t-ver") is not None
        linked = await auth.social_accounts(verified)
        assert [(a.provider, a.subject) for a in linked] == [
            ("trusted", "t-ver")
        ]


async def test_minimal_authenticator_without_link_by_email_attribute_inherits_policy() -> (
    None
):
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        minimal = MinimalProvider("minimal")
        assert not hasattr(minimal, "link_by_email")
        minimal.add("m-1", email="ann@example.com", email_verified=True)

        auth_off = make_auth(
            minimal, link_policy=LinkPolicy(link_by_email=False)
        )
        local = await auth_off.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(local)
        assert await auth_off.login_with("minimal", "m-1") is None
        assert await PolicySocial.find_all().count() == 0

        auth_on = make_auth(
            minimal, link_policy=LinkPolicy(link_by_email=True)
        )
        assert await auth_on.login_with("minimal", "m-1") is not None
        linked = await auth_on.social_accounts(local)
        assert [(a.provider, a.subject) for a in linked] == [
            ("minimal", "m-1")
        ]


async def test_resolve_identity_honors_registered_authenticator_link_by_email_override() -> (
    None
):
    async with init(PolicyMember, PolicyIdentifier, PolicyToken, PolicySocial):
        partner = FakeProvider("partner", link_by_email=False)
        trusted = FakeProvider("trusted", link_by_email=True)

        auth_allow = make_auth(
            partner, link_policy=LinkPolicy(link_by_email=True)
        )
        local = await auth_allow.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(local)
        partner_id = ProviderIdentity(
            provider="partner",
            subject="p-res",
            email="ann@example.com",
            email_verified=True,
        )
        assert await auth_allow.resolve_identity(partner_id) is None
        assert await auth_allow.social_accounts(local) == []

        auth_deny = make_auth(
            trusted, link_policy=LinkPolicy(link_by_email=False)
        )
        trusted_id = ProviderIdentity(
            provider="trusted",
            subject="t-res",
            email="ann@example.com",
            email_verified=True,
        )
        resolved = await auth_deny.resolve_identity(trusted_id)
        assert resolved is not None
        assert resolved.id == local.id
        linked = await auth_deny.social_accounts(local)
        assert [(a.provider, a.subject) for a in linked] == [
            ("trusted", "t-res")
        ]


@pytest.mark.parametrize("bad_value", ["yes", 1, 0])
def test_authenticator_with_non_bool_link_by_email_is_refused(
    bad_value: Any,
) -> None:
    provider = FakeProvider("partner", link_by_email=bad_value)
    with pytest.raises(AuthSetupError) as caught:
        make_auth(provider)
    assert "link_by_email" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "link_by_email" in caught.value.beanie_hint

"""OAuthService callback behavior under LinkPolicy."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from beanie.auth import (
    Auth,
    Identifier,
    Identifiers,
    LinkPolicy,
    MFARealm,
    ProviderIdentity,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.oauth import OIDC, Begun, OAuthService
from beanie.exceptions import OAuthError
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.feature

BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40


class OAuthPolicyMember(User):
    pass


class OAuthPolicyIdentifier(Identifier):
    pass


class OAuthPolicyToken(Token):
    pass


class OAuthPolicySocial(SocialAccount):
    pass


@pytest.fixture
async def oidc_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path) as pair:
        yield pair


@pytest.fixture
def idp(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return oidc_server[0]


@pytest.fixture
def provider(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> OIDC:
    server, routing = oidc_server
    return OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
    )


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


def make_service(
    providers: OIDC | list[OIDC],
    clock: MovableClock,
    *,
    link_policy: LinkPolicy | None = None,
) -> OAuthService:
    authenticators = [providers] if isinstance(providers, OIDC) else providers
    auth = Auth(
        user_model=OAuthPolicyMember,
        identifier_model=OAuthPolicyIdentifier,
        token_model=OAuthPolicyToken,
        identifiers=[Identifiers.email()],
        secrets=Secrets(current=SECRET),
        social=SocialSettings(
            social_model=OAuthPolicySocial,
            authenticators=authenticators,
            link_policy=link_policy,
        ),
        tokens=TokenSettings(policies={"web": Session()}),
        clock=clock,
        mfa=MFARealm.disabled(),
    )
    return OAuthService(auth, base_url=BASE_URL)


async def begin_and_authorize(
    svc: OAuthService,
    idp: LocalOIDC,
    *,
    provider_name: str = "fake",
    sub: str = "u-1",
    email: str = "ann@example.com",
    email_verified: bool = True,
) -> tuple[Begun, dict[str, str]]:
    begun = await svc.begin(provider_name)
    query = parse_qs(urlparse(begun.url).query)
    code = idp.authorize(
        sub=sub,
        redirect_uri=f"{BASE_URL}/oauth/{provider_name}/callback",
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        email=email,
        email_verified=email_verified,
    )
    return begun, {"code": code, "state": query["state"][0]}


async def verify_email(user: OAuthPolicyMember, clock: MovableClock) -> None:
    row = await OAuthPolicyIdentifier.find_one({"user_id": user.id})
    assert row is not None
    await row.set({OAuthPolicyIdentifier.verified_at: clock()})


async def test_the_creation_switched_on_makes_the_user(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        OAuthPolicyMember,
        OAuthPolicyIdentifier,
        OAuthPolicyToken,
        OAuthPolicySocial,
    ):
        svc = make_service(
            provider, clock, link_policy=LinkPolicy(create=True)
        )
        begun, query = await begin_and_authorize(svc, idp)
        finished = await svc.finish("fake", query, begun.cookie)
        assert finished.user is not None
        assert await OAuthPolicyMember.count() == 1


async def test_the_defaults_refuse_an_unknown_person_with_a_hint(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        OAuthPolicyMember,
        OAuthPolicyIdentifier,
        OAuthPolicyToken,
        OAuthPolicySocial,
    ):
        svc = make_service(provider, clock, link_policy=LinkPolicy())
        begun, query = await begin_and_authorize(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert caught.value.beanie_hint is not None
        assert "LinkPolicy(create=True)" in caught.value.beanie_hint
        assert await OAuthPolicyMember.count() == 0


async def test_partner_provider_with_link_by_email_false_cannot_auto_link_existing_user(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    corp = OIDC(
        "corp",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
    )
    partner = OIDC(
        "partner",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        link_by_email=False,
    )
    async with init(
        OAuthPolicyMember,
        OAuthPolicyIdentifier,
        OAuthPolicyToken,
        OAuthPolicySocial,
    ):
        svc = make_service(
            [corp, partner],
            clock,
            link_policy=LinkPolicy(link_by_email=True),
        )
        local = await svc.auth.register(
            identifiers={"email": "ann@example.com"},
            password="a long password",
        )
        await verify_email(local, clock)

        # Partner provider has link_by_email=False and MUST NOT auto-link or take over
        begun, query = await begin_and_authorize(
            svc, server, provider_name="partner", sub="partner-sub-1"
        )
        with pytest.raises(OAuthError) as caught:
            await svc.finish("partner", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "no user may log in" in caught.value.reason
        assert caught.value.beanie_hint is not None
        assert "LinkPolicy" in caught.value.beanie_hint
        assert await OAuthPolicySocial.count() == 0

        # Corporate provider (link_by_email=None) inherits Auth's LinkPolicy(link_by_email=True)
        begun, query = await begin_and_authorize(
            svc, server, provider_name="corp", sub="corp-sub-1"
        )
        finished = await svc.finish("corp", query, begun.cookie)
        assert finished.user.id == local.id
        linked = await svc.auth.social_accounts(local)
        assert [(a.provider, a.subject) for a in linked] == [
            ("corp", "corp-sub-1")
        ]


async def test_partner_provider_with_link_by_email_false_does_not_leak_unverified_local_user_and_allows_already_linked_login(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    partner = OIDC(
        "partner",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        link_by_email=False,
    )
    async with init(
        OAuthPolicyMember,
        OAuthPolicyIdentifier,
        OAuthPolicyToken,
        OAuthPolicySocial,
    ):
        svc = make_service(
            [partner],
            clock,
            link_policy=LinkPolicy(link_by_email=True),
        )
        # Unverified local account must get generic refusal, NOT unverified-email conflict
        unverified = await svc.auth.register(
            identifiers={"email": "bob@example.com"},
            password="a long password",
        )
        begun, query = await begin_and_authorize(
            svc,
            server,
            provider_name="partner",
            sub="partner-bob",
            email="bob@example.com",
        )
        with pytest.raises(OAuthError) as caught:
            await svc.finish("partner", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "no user may log in" in caught.value.reason
        assert "not verified" not in caught.value.reason
        assert caught.value.beanie_hint is not None
        assert "LinkPolicy" in caught.value.beanie_hint
        assert await svc.auth.social_accounts(unverified) == []

        # An already-linked SocialAccount on a provider with link_by_email=False still logs in
        await svc.auth.link_account(
            unverified,
            ProviderIdentity(
                provider="partner",
                subject="partner-bob",
                email="bob@example.com",
                email_verified=True,
            ),
        )
        begun, query = await begin_and_authorize(
            svc,
            server,
            provider_name="partner",
            sub="partner-bob",
            email="bob@example.com",
        )
        finished = await svc.finish("partner", query, begun.cookie)
        assert finished.user.id == unverified.id


async def test_partner_provider_with_link_by_email_false_and_create_true_does_not_take_over_existing_user(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    partner = OIDC(
        "partner",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        link_by_email=False,
    )
    async with init(
        OAuthPolicyMember,
        OAuthPolicyIdentifier,
        OAuthPolicyToken,
        OAuthPolicySocial,
    ):
        svc = make_service(
            [partner],
            clock,
            link_policy=LinkPolicy(create=True, link_by_email=True),
        )
        local = await svc.auth.register(
            identifiers={"email": "ann@example.com"},
            password="a long password",
        )
        await verify_email(local, clock)

        begun, query = await begin_and_authorize(
            svc, server, provider_name="partner", sub="partner-sub-1"
        )
        finished = await svc.finish("partner", query, begun.cookie)
        assert finished.user.id != local.id
        assert await svc.auth.social_accounts(local) == []
        assert await OAuthPolicyMember.count() == 2


async def test_provider_with_link_by_email_none_inherits_link_policy_false(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    assert provider.link_by_email is None
    async with init(
        OAuthPolicyMember,
        OAuthPolicyIdentifier,
        OAuthPolicyToken,
        OAuthPolicySocial,
    ):
        svc = make_service(
            provider, clock, link_policy=LinkPolicy(link_by_email=False)
        )
        local = await svc.auth.register(
            identifiers={"email": "ann@example.com"},
            password="a long password",
        )
        await verify_email(local, clock)

        begun, query = await begin_and_authorize(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "no user may log in" in caught.value.reason
        assert caught.value.beanie_hint is not None
        assert "LinkPolicy" in caught.value.beanie_hint
        assert await OAuthPolicySocial.count() == 0


async def test_provider_with_link_by_email_true_overrides_link_policy_false_and_honors_verification_invariants(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    trusted = OIDC(
        "trusted",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        link_by_email=True,
    )
    async with init(
        OAuthPolicyMember,
        OAuthPolicyIdentifier,
        OAuthPolicyToken,
        OAuthPolicySocial,
    ):
        svc = make_service(
            [trusted], clock, link_policy=LinkPolicy(link_by_email=False)
        )
        # Unverified local account must still raise the unverified-email conflict
        unverified = await svc.auth.register(
            identifiers={"email": "bob@example.com"},
            password="a long password",
        )
        begun, query = await begin_and_authorize(
            svc,
            server,
            provider_name="trusted",
            sub="trusted-bob",
            email="bob@example.com",
        )
        with pytest.raises(OAuthError) as caught:
            await svc.finish("trusted", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "not verified" in caught.value.reason
        assert caught.value.beanie_hint is not None
        assert "Verify" in caught.value.beanie_hint
        assert await svc.auth.social_accounts(unverified) == []

        # Unverified provider email must NOT link even when provider has link_by_email=True
        verified = await svc.auth.register(
            identifiers={"email": "ann@example.com"},
            password="a long password",
        )
        await verify_email(verified, clock)
        begun, query = await begin_and_authorize(
            svc,
            server,
            provider_name="trusted",
            sub="trusted-ann-unverified",
            email="ann@example.com",
            email_verified=False,
        )
        with pytest.raises(OAuthError) as caught_unverified:
            await svc.finish("trusted", query, begun.cookie)
        assert caught_unverified.value.beanie_code == "access_denied"
        assert "no user may log in" in caught_unverified.value.reason
        assert caught_unverified.value.beanie_hint is not None
        assert "LinkPolicy" in caught_unverified.value.beanie_hint
        assert await svc.auth.social_accounts(verified) == []

        # Verified provider email + verified local account links cleanly via link_by_email=True
        begun, query = await begin_and_authorize(
            svc,
            server,
            provider_name="trusted",
            sub="trusted-ann",
            email="ann@example.com",
        )
        finished = await svc.finish("trusted", query, begun.cookie)
        assert finished.user.id == verified.id
        linked = await svc.auth.social_accounts(verified)
        assert [(a.provider, a.subject) for a in linked] == [
            ("trusted", "trusted-ann")
        ]

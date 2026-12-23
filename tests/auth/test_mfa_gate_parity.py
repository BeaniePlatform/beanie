"""MFA gate parity between Auth.login, BasicStrategy, and provider email linking."""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from beanie import Document
from beanie.auth import (
    MFA,
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Factor,
    Hooks,
    Identifier,
    Identifiers,
    IdentifyReason,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.oauth import OIDC, Assurance, Begun, OAuthService
from beanie.database import Database, add_database
from beanie.exceptions import (
    AuthRefusedError,
    AuthSetupError,
    MFANotConfiguredError,
    OAuthError,
    SecondFactorRequiredError,
)
from tests.support.auth_providers import MovableClock
from tests.support.database import init, init_on, scratch_database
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
PASSWORD = "a long enough password"


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class AccountSocial(SocialAccount):
    pass


class AccountFactor(Factor):
    pass


class AccountRecoveryCode(RecoveryCode):
    pass


class UnboundFactor(Factor):
    pass


class BareDirectProvider:
    """Minimal Authenticator without an .assurance attribute."""

    def __init__(self, name: str = "bare") -> None:
        self.name = name
        self._identities: dict[str, ProviderIdentity] = {}

    def register(self, proof: str, identity: ProviderIdentity) -> None:
        self._identities[proof] = identity

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        if not isinstance(proof, str):
            return None
        return self._identities.get(proof)


class DirectProvider:
    """In-memory Authenticator returning a configured ProviderIdentity."""

    def __init__(
        self, name: str = "stub", *, assurance: Assurance | None = None
    ) -> None:
        self.name = name
        self.assurance = assurance
        self._identities: dict[str, ProviderIdentity] = {}

    def register(self, proof: str, identity: ProviderIdentity) -> None:
        self._identities[proof] = identity

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        if not isinstance(proof, str):
            return None
        return self._identities.get(proof)


def totp_code(secret: str, clock: MovableClock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def basic_request(username: str, password: str) -> RequestInfo:
    encoded = base64.b64encode(f"{username}:{password}".encode()).decode(
        "ascii"
    )
    return RequestInfo(headers={"authorization": f"Basic {encoded}"})


async def enroll_totp(
    mfa: MFA[Account], user: Account, clock: MovableClock
) -> None:
    enrollment = await mfa.begin_totp(user, password=PASSWORD)
    await mfa.confirm_totp(user, totp_code(enrollment.secret, clock))
    clock.advance(seconds=60)


async def verify_email(user: Account, email: str, clock: MovableClock) -> None:
    row = await AccountIdentifier.find_one(
        {"user_id": user.id, "kind": "email", "value": email}
    )
    assert row is not None
    await row.set({AccountIdentifier.verified_at: clock.now})


def build_auth(
    clock: MovableClock,
    *,
    realm: MFARealm,
    authenticators: list[Any] | None = None,
    link_policy: LinkPolicy | None = None,
    hooks: Hooks | None = None,
    database: Any = None,
) -> Auth[Account]:
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        mfa=realm,
        database=database,
        hooks=hooks,
        social=SocialSettings(
            social_model=AccountSocial,
            authenticators=authenticators or [],
            link_policy=link_policy or LinkPolicy(),
        ),
        tokens=TokenSettings(
            policies={"web": Session()},
            backends=[Backend(BasicTransport(), BasicStrategy())],
        ),
        secrets=Secrets(current=SECRET),
    )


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
def oidc_provider(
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


async def oauth_round_trip(
    svc: OAuthService, idp: LocalOIDC, **claims: Any
) -> tuple[Begun, dict[str, str]]:
    begun = await svc.begin("fake")
    query = parse_qs(urlparse(begun.url).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        **claims,
    )
    return begun, {"code": code, "state": query["state"][0]}


# -- HTTP Basic MFA gate parity with Auth.login ------------------------------


async def test_basic_on_auth_without_mfa_refuses_enrolled_user_in_mfa_realm() -> (
    None
):
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        realm = MFARealm.required(factor_model=AccountFactor)
        web = build_auth(clock, realm=realm)
        mfa: MFA[Account] = MFA(
            web,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        worker = build_auth(clock, realm=realm)

        ann = await web.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await worker.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        await enroll_totp(mfa, ann, clock)

        ann_req = basic_request("ann@example.com", PASSWORD)
        bob_req = basic_request("bob@example.com", PASSWORD)

        # Control: Auth with MFA refuses Basic for enrolled user
        web_ann = await web.identify(ann_req)
        assert web_ann.principal is None
        assert web_ann.reason is IdentifyReason.SECOND_FACTOR

        # Control: Auth without MFA refuses login for enrolled user
        with pytest.raises(MFANotConfiguredError) as caught:
            await worker.login(ann, policy="web")
        assert caught.value.beanie_code == "mfa_not_configured"
        assert "MFA" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "MFA" in caught.value.beanie_hint

        # Control: unenrolled user still gets through Basic on worker
        worker_bob = await worker.identify(bob_req)
        assert worker_bob.principal is not None
        assert worker_bob.principal.method == "basic"
        assert worker_bob.principal.user.id == bob.id

        # Parity: Basic on Auth without MFA must refuse enrolled user
        worker_ann = await worker.identify(ann_req)
        assert worker_ann.principal is None
        assert worker_ann.reason is IdentifyReason.SECOND_FACTOR


async def test_basic_on_auth_without_mfa_allows_unconfirmed_factor_and_checks_password_first() -> (
    None
):
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        realm = MFARealm.required(factor_model=AccountFactor)
        web = build_auth(clock, realm=realm)
        mfa: MFA[Account] = MFA(
            web,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        worker = build_auth(clock, realm=realm)

        ann = await web.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        carol = await web.register(
            identifiers={"email": "carol@example.com"}, password=PASSWORD
        )
        await enroll_totp(mfa, ann, clock)
        # Carol starts enrollment but never confirms it.
        await mfa.begin_totp(carol, password=PASSWORD)

        # Unconfirmed factor must not block Basic on worker (same as web and login).
        carol_req = basic_request("carol@example.com", PASSWORD)
        web_carol = await web.identify(carol_req)
        assert web_carol.principal is not None
        assert web_carol.principal.user.id == carol.id

        worker_carol = await worker.identify(carol_req)
        assert worker_carol.principal is not None
        assert worker_carol.principal.method == "basic"
        assert worker_carol.principal.user.id == carol.id

        # Wrong password for an MFA-enrolled user must report INVALID, not SECOND_FACTOR.
        wrong_pw_req = basic_request("ann@example.com", "wrong password value")
        worker_wrong = await worker.identify(wrong_pw_req)
        assert worker_wrong.principal is None
        assert worker_wrong.reason is IdentifyReason.INVALID


async def test_basic_on_auth_without_mfa_respects_pinned_database() -> None:
    async with (
        scratch_database("mfa_basic_pinned_auth") as auth_db,
        scratch_database("mfa_basic_pinned_tenant") as tenant_db,
    ):
        clock = MovableClock()
        realm = MFARealm.required(factor_model=AccountFactor)
        web = build_auth(clock, realm=realm, database=auth_db)
        mfa: MFA[Account] = MFA(
            web,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        worker = build_auth(clock, realm=realm, database=auth_db)
        models: list[type[Document]] = [
            Account,
            AccountIdentifier,
            AccountToken,
            AccountSocial,
            AccountFactor,
            AccountRecoveryCode,
        ]
        # tenant_db is the default database (no factors enrolled there);
        # auth_db is an additional database that web and worker are pinned to.
        await init_on(tenant_db, *models)
        await add_database(auth_db, document_models=models)

        ann = await web.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await enroll_totp(mfa, ann, clock)

        # Even with tenant_db as both default and active Database, Basic on
        # worker must consult its pinned auth_db where ann's factor lives.
        async with Database(tenant_db):
            worker_ann = await worker.identify(
                basic_request("ann@example.com", PASSWORD)
            )
            assert worker_ann.principal is None
            assert worker_ann.reason is IdentifyReason.SECOND_FACTOR


async def test_basic_on_unbound_mfa_realm_store_raises_setup_error() -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
    ):
        clock = MovableClock()
        worker = build_auth(
            clock, realm=MFARealm.required(factor_model=UnboundFactor)
        )
        await worker.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        ann_req = basic_request("ann@example.com", PASSWORD)
        with pytest.raises(AuthSetupError) as caught:
            await worker.identify(ann_req)
        assert "UnboundFactor" in str(caught.value)
        assert caught.value.beanie_code != "mfa_not_configured"
        assert caught.value.beanie_hint is not None
        assert "init_beanie" in caught.value.beanie_hint


async def test_basic_on_disabled_mfa_realm_allows_user_with_password() -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
    ):
        clock = MovableClock()
        plain = build_auth(clock, realm=MFARealm.disabled())
        ann = await plain.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        result = await plain.identify(
            basic_request("ann@example.com", PASSWORD)
        )
        assert result.principal is not None
        assert result.principal.method == "basic"
        assert result.principal.user.id == ann.id


# -- Refused provider login must not persist link_by_email SocialAccount -----


async def test_refused_oauth_callback_does_not_persist_email_link(
    oidc_provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        realm = MFARealm.required(factor_model=AccountFactor)
        auth = build_auth(
            clock,
            realm=realm,
            authenticators=[oidc_provider],
            link_policy=LinkPolicy(create=False, link_by_email=True),
        )
        mfa: MFA[Account] = MFA(
            auth,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(ann, "ann@example.com", clock)
        await enroll_totp(mfa, ann, clock)

        begun, query = await oauth_round_trip(
            svc,
            idp,
            sub="stranger-sub",
            email="ann@example.com",
            email_verified=True,
        )
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "second factor" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "authenticator" in caught.value.beanie_hint

        links = await AccountSocial.find({"user_id": ann.id}).to_list()
        assert links == []


async def test_refused_login_with_does_not_persist_email_link() -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        provider = DirectProvider("stub")
        provider.register(
            "stranger-proof",
            ProviderIdentity(
                provider="stub",
                subject="stranger-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        realm = MFARealm.required(factor_model=AccountFactor)
        auth = build_auth(
            clock,
            realm=realm,
            authenticators=[provider],
            link_policy=LinkPolicy(create=False, link_by_email=True),
        )
        mfa: MFA[Account] = MFA(
            auth,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )

        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(ann, "ann@example.com", clock)
        await enroll_totp(mfa, ann, clock)

        with pytest.raises(SecondFactorRequiredError) as caught:
            await auth.login_with("stub", "stranger-proof")
        assert caught.value.beanie_code == "second_factor_required"
        assert "second factor" in str(caught.value)
        assert caught.value.pending

        links = await AccountSocial.find({"user_id": ann.id}).to_list()
        assert links == []


async def test_refused_mfa_not_configured_does_not_persist_email_link(
    oidc_provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        provider = DirectProvider("stub")
        provider.register(
            "stranger-proof",
            ProviderIdentity(
                provider="stub",
                subject="stranger-stub-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        realm = MFARealm.required(factor_model=AccountFactor)
        web = build_auth(clock, realm=realm)
        mfa: MFA[Account] = MFA(
            web,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        worker = build_auth(
            clock,
            realm=realm,
            authenticators=[provider, oidc_provider],
            link_policy=LinkPolicy(create=False, link_by_email=True),
        )
        worker_svc = OAuthService(worker, base_url=BASE_URL)

        ann = await web.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(ann, "ann@example.com", clock)
        await enroll_totp(mfa, ann, clock)

        with pytest.raises(MFANotConfiguredError) as stub_caught:
            await worker.login_with("stub", "stranger-proof")
        assert stub_caught.value.beanie_code == "mfa_not_configured"
        assert "MFA" in str(stub_caught.value)
        assert stub_caught.value.beanie_hint is not None

        begun, query = await oauth_round_trip(
            worker_svc,
            idp,
            sub="stranger-oidc-sub",
            email="ann@example.com",
            email_verified=True,
        )
        with pytest.raises(MFANotConfiguredError) as oidc_caught:
            await worker_svc.finish("fake", query, begun.cookie)
        assert oidc_caught.value.beanie_code == "mfa_not_configured"
        assert "MFA" in str(oidc_caught.value)
        assert oidc_caught.value.beanie_hint is not None

        links = await AccountSocial.find({"user_id": ann.id}).to_list()
        assert links == []


async def test_refused_on_login_hook_does_not_persist_email_link(
    oidc_provider: OIDC, idp: LocalOIDC
) -> None:
    def refuse_login(_user: Account) -> None:
        raise AuthRefusedError(
            "blocked by policy",
            hint="Contact support to restore access.",
        )

    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
    ):
        clock = MovableClock()
        provider = DirectProvider("stub")
        provider.register(
            "hook-proof",
            ProviderIdentity(
                provider="stub",
                subject="hook-stub-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        auth = build_auth(
            clock,
            realm=MFARealm.disabled(),
            authenticators=[provider, oidc_provider],
            link_policy=LinkPolicy(create=False, link_by_email=True),
            hooks=Hooks(on_login=refuse_login),
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(ann, "ann@example.com", clock)

        with pytest.raises(AuthRefusedError) as stub_caught:
            await auth.login_with("stub", "hook-proof")
        assert "blocked by policy" in str(stub_caught.value)
        assert stub_caught.value.beanie_hint is not None

        begun, query = await oauth_round_trip(
            svc,
            idp,
            sub="hook-oidc-sub",
            email="ann@example.com",
            email_verified=True,
        )
        with pytest.raises(AuthRefusedError) as oidc_caught:
            await svc.finish("fake", query, begun.cookie)
        assert "blocked by policy" in str(oidc_caught.value)
        assert oidc_caught.value.beanie_hint is not None

        links = await AccountSocial.find({"user_id": ann.id}).to_list()
        assert links == []


async def test_refused_email_link_preserves_preexisting_social_link(
    oidc_provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        provider = DirectProvider("stub")
        provider.register(
            "stranger-proof",
            ProviderIdentity(
                provider="stub",
                subject="stranger-stub-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        realm = MFARealm.required(factor_model=AccountFactor)
        auth = build_auth(
            clock,
            realm=realm,
            authenticators=[provider, oidc_provider],
            link_policy=LinkPolicy(create=False, link_by_email=True),
        )
        mfa: MFA[Account] = MFA(
            auth,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(ann, "ann@example.com", clock)
        await auth.link_account(
            ann,
            ProviderIdentity(
                provider="existing",
                subject="ann-existing-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        await enroll_totp(mfa, ann, clock)

        with pytest.raises(SecondFactorRequiredError) as stub_caught:
            await auth.login_with("stub", "stranger-proof")
        assert stub_caught.value.beanie_code == "second_factor_required"
        assert stub_caught.value.pending

        begun, query = await oauth_round_trip(
            svc,
            idp,
            sub="stranger-oidc-sub",
            email="ann@example.com",
            email_verified=True,
        )
        with pytest.raises(OAuthError) as oidc_caught:
            await svc.finish("fake", query, begun.cookie)
        assert oidc_caught.value.beanie_code == "access_denied"
        assert "second factor" in str(oidc_caught.value)

        links = await AccountSocial.find({"user_id": ann.id}).to_list()
        assert len(links) == 1
        assert links[0].provider == "existing"
        assert links[0].subject == "ann-existing-sub"


async def test_accepted_login_with_and_oauth_callback_persist_email_link(
    oidc_provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        provider = DirectProvider("stub")
        provider.register(
            "bob-proof",
            ProviderIdentity(
                provider="stub",
                subject="bob-stub-sub",
                email="bob@example.com",
                email_verified=True,
            ),
        )
        realm = MFARealm.required(factor_model=AccountFactor)
        auth = build_auth(
            clock,
            realm=realm,
            authenticators=[provider, oidc_provider],
            link_policy=LinkPolicy(create=False, link_by_email=True),
        )
        MFA(
            auth,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        await verify_email(bob, "bob@example.com", clock)

        issued = await auth.login_with("stub", "bob-proof")
        assert issued is not None
        assert issued.token
        stub_links = await AccountSocial.find(
            {"user_id": bob.id, "provider": "stub"}
        ).to_list()
        assert len(stub_links) == 1
        assert stub_links[0].subject == "bob-stub-sub"

        # Repeat login with the already-linked provider reuses the existing link.
        repeat = await auth.login_with("stub", "bob-proof")
        assert repeat is not None
        assert repeat.token
        assert (
            await AccountSocial.find(
                {"user_id": bob.id, "provider": "stub"}
            ).count()
            == 1
        )

        # Direct resolve_identity still links immediately by verified e-mail.
        resolved = await auth.resolve_identity(
            ProviderIdentity(
                provider="direct",
                subject="bob-direct-sub",
                email="bob@example.com",
                email_verified=True,
            )
        )
        assert resolved is not None
        assert resolved.id == bob.id
        assert (
            await AccountSocial.find(
                {"user_id": bob.id, "provider": "direct"}
            ).count()
            == 1
        )

        begun, query = await oauth_round_trip(
            svc,
            idp,
            sub="bob-oidc-sub",
            email="bob@example.com",
            email_verified=True,
        )
        done = await svc.finish("fake", query, begun.cookie)
        assert done.issued is not None
        assert done.issued.token
        oidc_links = await AccountSocial.find(
            {"user_id": bob.id, "provider": "fake"}
        ).to_list()
        assert len(oidc_links) == 1
        assert oidc_links[0].subject == "bob-oidc-sub"


# -- Provider AMR local MFA gate (Assurance opt-in & same-request link_by_email) --


async def test_provider_two_factor_amr_without_assurance_still_requires_local_mfa(
    oidc_provider: OIDC, idp: LocalOIDC
) -> None:
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        stub = DirectProvider("stub")
        stub.register(
            "pwd-otp",
            ProviderIdentity(
                provider="stub",
                subject="ann-stub-sub",
                email="ann@example.com",
                email_verified=True,
                amr=("pwd", "otp"),
            ),
        )
        stub.register(
            "mfa-only",
            ProviderIdentity(
                provider="stub",
                subject="ann-stub-sub",
                email="ann@example.com",
                email_verified=True,
                amr=("mfa",),
            ),
        )
        bare = BareDirectProvider("bare")
        bare.register(
            "pwd-otp",
            ProviderIdentity(
                provider="bare",
                subject="ann-bare-sub",
                email="ann@example.com",
                email_verified=True,
                amr=("pwd", "otp"),
            ),
        )
        realm = MFARealm.required(factor_model=AccountFactor)
        auth = build_auth(
            clock,
            realm=realm,
            authenticators=[stub, bare, oidc_provider],
            link_policy=LinkPolicy(create=False, link_by_email=False),
        )
        mfa: MFA[Account] = MFA(
            auth,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(ann, "ann@example.com", clock)
        await auth.link_account(
            ann,
            ProviderIdentity(
                provider="stub",
                subject="ann-stub-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        await auth.link_account(
            ann,
            ProviderIdentity(
                provider="bare",
                subject="ann-bare-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        await auth.link_account(
            ann,
            ProviderIdentity(
                provider="fake",
                subject="ann-oidc-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        await enroll_totp(mfa, ann, clock)

        for proof in ("pwd-otp", "mfa-only"):
            with pytest.raises(SecondFactorRequiredError) as stub_caught:
                await auth.login_with("stub", proof)
            assert stub_caught.value.beanie_code == "second_factor_required"
            assert "second factor" in str(stub_caught.value)
            assert stub_caught.value.pending

        with pytest.raises(SecondFactorRequiredError) as bare_caught:
            await auth.login_with("bare", "pwd-otp")
        assert bare_caught.value.beanie_code == "second_factor_required"
        assert "second factor" in str(bare_caught.value)
        assert bare_caught.value.pending

        for amr in (["pwd", "otp"], ["mfa"]):
            idp.id_token_overrides = {"amr": amr}
            begun, query = await oauth_round_trip(
                svc,
                idp,
                sub="ann-oidc-sub",
                email="ann@example.com",
                email_verified=True,
            )
            with pytest.raises(OAuthError) as oidc_caught:
                await svc.finish("fake", query, begun.cookie)
            assert oidc_caught.value.beanie_code == "access_denied"
            assert "second factor" in str(oidc_caught.value)
            assert oidc_caught.value.beanie_hint is not None
            assert "authenticator" in oidc_caught.value.beanie_hint

        assert await AccountToken.find({"user_id": ann.id}).count() == 0


async def test_same_request_link_by_email_never_skips_local_mfa_even_with_assurance(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, routing = oidc_server
    assured_oidc = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=idp.client_id,
        client_secret=idp.client_secret,
        transport=routing,
        assurance=Assurance(factors=2),
    )
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountSocial,
        AccountFactor,
        AccountRecoveryCode,
    ):
        clock = MovableClock()
        assured_stub = DirectProvider("stub", assurance=Assurance(factors=2))
        assured_stub.register(
            "stranger-proof",
            ProviderIdentity(
                provider="stub",
                subject="stranger-stub-sub",
                email="ann@example.com",
                email_verified=True,
                amr=("pwd", "otp"),
            ),
        )
        assured_stub.register(
            "linked-one-factor",
            ProviderIdentity(
                provider="stub",
                subject="ann-existing-stub-sub",
                email="ann@example.com",
                email_verified=True,
                amr=("pwd",),
            ),
        )
        realm = MFARealm.required(factor_model=AccountFactor)
        auth = build_auth(
            clock,
            realm=realm,
            authenticators=[assured_stub, assured_oidc],
            link_policy=LinkPolicy(create=False, link_by_email=True),
        )
        mfa: MFA[Account] = MFA(
            auth,
            issuer="Acme",
            factor_model=AccountFactor,
            recovery_model=AccountRecoveryCode,
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await verify_email(ann, "ann@example.com", clock)
        # Pre-link another provider AND another subject on each of the same providers,
        # so any check that ignores (provider, subject) identity would fail to catch
        # same-request link_by_email for an unlinked subject.
        preexisting = [
            ProviderIdentity(
                provider="other",
                subject="ann-other-sub",
                email="ann@example.com",
                email_verified=True,
            ),
            ProviderIdentity(
                provider="stub",
                subject="ann-existing-stub-sub",
                email="ann@example.com",
                email_verified=True,
            ),
            ProviderIdentity(
                provider="fake",
                subject="ann-existing-oidc-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        ]
        for ident in preexisting:
            await auth.link_account(ann, ident)
        await enroll_totp(mfa, ann, clock)

        # Already-linked provider with Assurance(factors=2) but only 1 factor in amr -> MUST still require local MFA
        with pytest.raises(SecondFactorRequiredError) as weak_caught:
            await auth.login_with("stub", "linked-one-factor")
        assert weak_caught.value.beanie_code == "second_factor_required"
        assert "second factor" in str(weak_caught.value)
        assert weak_caught.value.pending

        # Never-linked (provider, subject) joined by link_by_email MUST still require local MFA
        with pytest.raises(SecondFactorRequiredError) as stub_caught:
            await auth.login_with("stub", "stranger-proof")
        assert stub_caught.value.beanie_code == "second_factor_required"
        assert "second factor" in str(stub_caught.value)
        assert stub_caught.value.pending

        for amr in (["pwd", "otp"], ["mfa"]):
            idp.id_token_overrides = {"amr": amr}
            begun, query = await oauth_round_trip(
                svc,
                idp,
                sub="stranger-oidc-sub",
                email="ann@example.com",
                email_verified=True,
            )
            with pytest.raises(OAuthError) as oidc_caught:
                await svc.finish("fake", query, begun.cookie)
            assert oidc_caught.value.beanie_code == "access_denied"
            assert "second factor" in str(oidc_caught.value)
            assert oidc_caught.value.beanie_hint is not None
            assert "authenticator" in oidc_caught.value.beanie_hint

        # Neither new links nor sessions may be persisted after refusal
        stored_links = await AccountSocial.find({"user_id": ann.id}).to_list()
        assert {(row.provider, row.subject) for row in stored_links} == {
            ("other", "ann-other-sub"),
            ("stub", "ann-existing-stub-sub"),
            ("fake", "ann-existing-oidc-sub"),
        }
        assert await AccountToken.find({"user_id": ann.id}).count() == 0

        # Control: once explicitly linked, the same Assurance(factors=2) provider completes login
        await auth.link_account(
            ann,
            ProviderIdentity(
                provider="stub",
                subject="stranger-stub-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )
        await auth.link_account(
            ann,
            ProviderIdentity(
                provider="fake",
                subject="stranger-oidc-sub",
                email="ann@example.com",
                email_verified=True,
            ),
        )

        stub_issued = await auth.login_with("stub", "stranger-proof")
        assert stub_issued is not None
        assert stub_issued.token

        idp.id_token_overrides = {"amr": ["pwd", "otp"]}
        begun, query = await oauth_round_trip(
            svc,
            idp,
            sub="stranger-oidc-sub",
            email="ann@example.com",
            email_verified=True,
        )
        oidc_done = await svc.finish("fake", query, begun.cookie)
        assert oidc_done.issued is not None
        assert oidc_done.issued.token

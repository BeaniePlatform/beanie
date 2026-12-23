"""Auth and MFA stay pinned to one explicit database even inside Database()."""

import base64
import hashlib
import hmac
import struct
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from beanie import Document
from beanie.auth import (
    MFA,
    AccessRefresh,
    Auth,
    Factor,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    LinkPolicy,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    RevokedJWT,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    UsedLogoutToken,
    User,
)
from beanie.auth.oauth import LogoutRequest, OAuthService
from beanie.database import Database, add_database
from beanie.exceptions import AuthSetupError, CollectionNotInitializedError
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
NEW_PASSWORD = "a brand new strong password"
SECRET = "p" * 40
TOTP_START = datetime(2090, 1, 1, 12, 0, 7, tzinfo=UTC)


class PinnedMember(User):
    pass


class PinnedIdentifier(Identifier):
    pass


class PinnedToken(Token):
    pass


class PinnedSocial(SocialAccount):
    pass


class PinnedFactor(Factor):
    pass


class PinnedRecovery(RecoveryCode):
    pass


class PinnedRevokedJWT(RevokedJWT):
    pass


class PinnedLogoutJTI(UsedLogoutToken):
    pass


class UnboundMember(User):
    pass


class UnboundFactor(Factor):
    pass


class TenantNote(Document):
    title: str


class Clock:
    def __init__(self) -> None:
        self.now = TOTP_START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def totp_code(secret: str, clock: Clock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def make_auth(
    *,
    clock: Clock | None = None,
    mfa: MFARealm | None = None,
    database: Any = None,
) -> Auth[PinnedMember]:
    kwargs: dict[str, Any] = {
        "user_model": PinnedMember,
        "identifier_model": PinnedIdentifier,
        "token_model": PinnedToken,
        "hasher": PasswordHasher(scrypt_n=2**12),
        "identifiers": [Identifiers.email()],
        "mfa": mfa if mfa is not None else MFARealm.disabled(),
        "secrets": Secrets(current=SECRET),
        "social": SocialSettings(social_model=PinnedSocial),
        "tokens": TokenSettings(
            policies={"web": Session(), "mobile": AccessRefresh()}
        ),
    }
    if clock is not None:
        kwargs["clock"] = clock
    if database is not None:
        kwargs["database"] = database
    return Auth(**kwargs)


async def exercise_auth_lifecycle(
    auth: Auth[PinnedMember], email: str
) -> tuple[PinnedMember, str]:
    user = await auth.register(identifiers={"email": email}, password=PASSWORD)
    found = await auth.find_user("email", email)
    assert found is not None
    assert found.id == user.id

    web_issued = await auth.login(user, policy="web")
    assert isinstance(web_issued, Issued)
    mobile_issued = await auth.login(user, policy="mobile")
    assert isinstance(mobile_issued, Issued)
    assert mobile_issued.refresh_token is not None

    identified = await auth.identify(
        RequestInfo(cookies={auth.cookie_name: web_issued.token})
    )
    assert identified.principal is not None
    assert identified.principal.user.id == user.id

    refreshed = await auth.refresh(mobile_issued.refresh_token)
    assert refreshed is not None
    assert refreshed.token

    active = await auth.tokens(user)
    assert len(active) >= 2

    assert await auth.logout(web_issued.token) is True
    assert await auth.revoke_all(user) >= 1

    await auth.set_password(user, NEW_PASSWORD)
    verified = await auth.authenticate(email, NEW_PASSWORD)
    assert verified is not None
    assert verified.id == user.id
    return user, web_issued.token


async def test_auth_lifecycle_stays_on_pinned_database_inside_Database() -> (
    None
):
    async with (
        scratch_database("auth_main") as auth_db,
        scratch_database("auth_tenant") as tenant_db,
    ):
        auth = make_auth()
        await init_on(auth_db, *auth.models, TenantNote)
        # Prepare both TenantNote and auth models on tenant_db: even when
        # tenant_db is known, every Auth operation must stay pinned to auth_db.
        await add_database(
            tenant_db, document_models=[*auth.models, TenantNote]
        )

        async with Database(tenant_db):
            await TenantNote(title="tenant-only").insert()
            assert await TenantNote.find_all().count() == 1
            user, web_token = await exercise_auth_lifecycle(
                auth, "ann@example.com"
            )

        # Application model went to tenant_db, not auth_db.
        assert await TenantNote.find_all().count() == 0
        # All Auth records (user, identifier, tokens, last_login) live in auth_db.
        assert (
            await PinnedMember.get_pymongo_collection(
                tenant_db
            ).count_documents({})
            == 0
        )
        assert (
            await PinnedIdentifier.get_pymongo_collection(
                tenant_db
            ).count_documents({})
            == 0
        )
        assert (
            await PinnedToken.get_pymongo_collection(
                tenant_db
            ).count_documents({})
            == 0
        )
        stored = await PinnedMember.get_pymongo_collection(auth_db).find_one(
            {"_id": user.id}
        )
        assert stored is not None
        assert stored["last_login"] is not None
        assert (
            await PinnedIdentifier.get_pymongo_collection(
                auth_db
            ).count_documents({})
            == 1
        )
        assert await auth.lookup(web_token) is None


async def test_auth_explicit_database_parameter_pins_all_operations_and_validates_type() -> (
    None
):
    with pytest.raises(AuthSetupError) as caught:
        make_auth(database="not-a-database")
    assert "database" in str(caught.value).lower()
    assert "AsyncDatabase" in (caught.value.beanie_hint or "")

    async with (
        scratch_database("auth_default") as default_db,
        scratch_database("auth_explicit") as explicit_db,
    ):
        auth = make_auth(database=explicit_db)
        await init_on(
            default_db,
            *auth.models,
            databases=[explicit_db],
        )

        # Even inside Database(default_db), Auth is explicitly pinned to
        # explicit_db for every read and write.
        async with Database(default_db):
            user, web_token = await exercise_auth_lifecycle(
                auth, "bob@example.com"
            )

        assert (
            await PinnedMember.get_pymongo_collection(
                default_db
            ).count_documents({})
            == 0
        )
        assert (
            await PinnedIdentifier.get_pymongo_collection(
                default_db
            ).count_documents({})
            == 0
        )
        assert (
            await PinnedToken.get_pymongo_collection(
                default_db
            ).count_documents({})
            == 0
        )
        stored = await PinnedMember.get_pymongo_collection(
            explicit_db
        ).find_one({"_id": user.id})
        assert stored is not None
        assert stored["last_login"] is not None
        assert (
            await PinnedIdentifier.get_pymongo_collection(
                explicit_db
            ).count_documents({})
            == 1
        )
        assert (
            await PinnedToken.get_pymongo_collection(
                explicit_db
            ).count_documents({})
            >= 1
        )
        assert await auth.lookup(web_token) is None


async def test_mfa_and_mfa_realm_stay_on_auth_pinned_database_inside_Database() -> (
    None
):
    async with (
        scratch_database("mfa_main") as auth_db,
        scratch_database("mfa_tenant") as tenant_db,
    ):
        clock = Clock()
        realm = MFARealm.required(factor_model=PinnedFactor)
        auth = make_auth(clock=clock, mfa=realm)
        mfa = MFA(auth, issuer="Acme", recovery_model=PinnedRecovery)
        await init_on(
            auth_db, *auth.models, PinnedFactor, PinnedRecovery, TenantNote
        )
        await add_database(
            tenant_db,
            document_models=[
                *auth.models,
                PinnedFactor,
                PinnedRecovery,
                TenantNote,
            ],
        )

        async with Database(tenant_db):
            user = await auth.register(
                identifiers={"email": "mfa@example.com"}, password=PASSWORD
            )
            enrollment = await mfa.begin_totp(user, password=PASSWORD)
            recovery_codes = await mfa.confirm_totp(
                user, totp_code(enrollment.secret, clock)
            )
            assert len(recovery_codes) == 10
            assert await mfa.is_enrolled(user) is True
            assert await auth.mfa_realm.enrolled(user) is True

            # Wrong code exercises _wrong() raw collection update on auth_db.
            assert await mfa.verify(user, "000000") is False

            clock.advance(60)
            pending = await mfa.challenge(user, policy="web")
            finished = await mfa.finish(
                pending, totp_code(enrollment.secret, clock)
            )
            assert finished is not None
            _, policy, proof = finished
            issued = await auth.login(user, policy=policy, second_factor=proof)
            assert isinstance(issued, Issued)

            # Recovery code verification and regeneration hit recovery collection.
            assert await mfa.verify(user, recovery_codes[0]) is True
            clock.advance(60)
            regenerated = await mfa.new_recovery_codes(
                user, totp_code(enrollment.secret, clock)
            )
            assert len(regenerated) == 10
            assert regenerated[0] not in recovery_codes

            await mfa.disable(user, regenerated[0])
            assert await mfa.is_enrolled(user) is False

        assert (
            await PinnedFactor.get_pymongo_collection(
                tenant_db
            ).count_documents({})
            == 0
        )
        assert (
            await PinnedRecovery.get_pymongo_collection(
                tenant_db
            ).count_documents({})
            == 0
        )
        assert await auth.lookup(issued.token) is not None


async def test_mfa_explicit_database_parameter_pins_operations_and_validates_type() -> (
    None
):
    clock = Clock()
    validation_auth = make_auth(
        clock=clock, mfa=MFARealm.required(factor_model=PinnedFactor)
    )
    with pytest.raises(AuthSetupError) as caught:
        MFA(
            validation_auth,
            issuer="Acme",
            recovery_model=PinnedRecovery,
            database="not-a-database",
        )
    assert "database" in str(caught.value).lower()
    assert "AsyncDatabase" in (caught.value.beanie_hint or "")

    async with (
        scratch_database("mfa_default") as default_db,
        scratch_database("mfa_explicit") as explicit_db,
    ):
        realm = MFARealm.required(factor_model=PinnedFactor)
        # Auth uses default_db while MFA is explicitly pinned to explicit_db,
        # proving MFA(database=...) overrides Auth's database rather than
        # falling back to it.
        auth = make_auth(clock=clock, mfa=realm)
        mfa = MFA(
            auth,
            issuer="Acme",
            recovery_model=PinnedRecovery,
            database=explicit_db,
        )
        await init_on(
            default_db,
            *auth.models,
            PinnedFactor,
            PinnedRecovery,
            databases=[explicit_db],
        )

        async with Database(default_db):
            user = await auth.register(
                identifiers={"email": "mfa-explicit@example.com"},
                password=PASSWORD,
            )
            enrollment = await mfa.begin_totp(user, password=PASSWORD)
            recovery_codes = await mfa.confirm_totp(
                user, totp_code(enrollment.secret, clock)
            )
            assert len(recovery_codes) == 10
            assert await mfa.is_enrolled(user) is True
            assert await mfa.verify(user, "000000") is False
            clock.advance(60)
            assert (
                await mfa.verify(user, totp_code(enrollment.secret, clock))
                is True
            )

        assert (
            await PinnedFactor.get_pymongo_collection(
                default_db
            ).count_documents({})
            == 0
        )
        assert (
            await PinnedRecovery.get_pymongo_collection(
                default_db
            ).count_documents({})
            == 0
        )
        assert (
            await PinnedFactor.get_pymongo_collection(
                explicit_db
            ).count_documents({})
            == 1
        )
        assert (
            await PinnedRecovery.get_pymongo_collection(
                explicit_db
            ).count_documents({})
            == 10
        )


async def test_jwt_revocation_social_links_and_backchannel_logout_stay_pinned() -> (
    None
):
    class StaticLogoutProvider:
        name = "idp"
        redirect = True
        logout = True

        async def identify(self, proof: Any) -> ProviderIdentity:
            return ProviderIdentity(provider=self.name, subject="sub-1")

        async def start(
            self, *, state: str, nonce: str, verifier: str, redirect_uri: str
        ) -> str:
            return f"https://idp.example/authorize?state={state}"

        async def finish(
            self, *, code: str, verifier: str, redirect_uri: str
        ) -> ProviderIdentity:
            return ProviderIdentity(provider=self.name, subject="sub-1")

        async def logout_request(self, token: str) -> LogoutRequest:
            return LogoutRequest(
                jti=f"jti-{token}",
                subject="sub-1",
                sid=None,
                expires_at=int(TOTP_START.timestamp()) + 600,
            )

    async with (
        scratch_database("extra_main") as auth_db,
        scratch_database("extra_tenant") as tenant_db,
    ):
        clock = Clock()
        sent_links: list[str] = []

        def on_verify(
            user: PinnedMember, identifier: PinnedIdentifier, link: str
        ) -> None:
            sent_links.append(link)

        provider = StaticLogoutProvider()
        auth = Auth(
            user_model=PinnedMember,
            identifier_model=PinnedIdentifier,
            token_model=PinnedToken,
            hasher=PasswordHasher(scrypt_n=2**12),
            identifiers=[Identifiers.email()],
            clock=clock,
            mfa=MFARealm.disabled(),
            secrets=Secrets(current=SECRET),
            links=LinkSettings(on_verify_requested=on_verify),
            social=SocialSettings(
                social_model=PinnedSocial,
                authenticators=[provider],
                link_policy=LinkPolicy(create=True, link_by_email=True),
                logout_jti_model=PinnedLogoutJTI,
            ),
            tokens=TokenSettings(
                jwt=JWTConfig(
                    secret=SECRET, issuer="https://app.test", audience="api"
                ),
                jwt_revoked_model=PinnedRevokedJWT,
                policies={
                    "web": Session(),
                    "mobile": AccessRefresh(access_format="jwt"),
                },
            ),
        )
        service = OAuthService(auth, base_url="https://app.test")
        await init_on(auth_db, *auth.models, TenantNote)
        await add_database(
            tenant_db, document_models=[*auth.models, TenantNote]
        )

        async with Database(tenant_db):
            # 1. Social identity resolution, lookup, linking, note update, unlinking
            identity = ProviderIdentity(
                provider="idp",
                subject="sub-1",
                email="social@example.com",
                email_verified=True,
                name="Initial Name",
            )
            created = await auth.resolve_identity(identity)
            assert created is not None
            assert await auth.find_user_by_social("idp", "sub-1") is not None
            clock.advance(120)
            updated_identity = ProviderIdentity(
                provider="idp",
                subject="sub-1",
                email="social@example.com",
                email_verified=True,
                name="Updated Name",
            )
            assert await auth.resolve_identity(updated_identity) is not None

            extra_identity = ProviderIdentity(provider="idp2", subject="sub-2")
            await auth.link_account(created, extra_identity)
            assert len(await auth.social_accounts(created)) == 2
            assert await auth.unlink_account(created, "idp2") is True
            assert len(await auth.social_accounts(created)) == 1

            # 2. Verification links (must use an unverified identifier; BT-153
            # makes verify_identifier single-use and refuses already-verified rows)
            unverified = await auth.register(
                identifiers={"email": "unverified@example.com"},
                password=PASSWORD,
            )
            await auth.request_verification(unverified, "email")
            assert len(sent_links) == 1
            verified = await auth.verify_identifier(sent_links[0])
            assert verified is not None
            assert verified.verified_at is not None

            # 3. JWT revocation via revoke_jwt() and logout()
            jwt_pair = await auth.login(created, policy="mobile")
            assert isinstance(jwt_pair, Issued)
            assert await auth.revoke_jwt(jwt_pair.token) is True
            assert await auth.principal_for_jwt(jwt_pair.token) is None

            jwt_pair_2 = await auth.login(created, policy="mobile")
            assert isinstance(jwt_pair_2, Issued)
            assert await auth.logout(jwt_pair_2.token) is True
            assert await auth.principal_for_jwt(jwt_pair_2.token) is None

            # 4. OAuth backchannel logout by subject (reads social_model + writes logout_jti_model)
            provider_session = await auth.login(
                created, policy="web", provider="idp", provider_sid="sid-1"
            )
            assert isinstance(provider_session, Issued)
            ended = await service.backchannel_logout("idp", "logout-1")
            assert ended >= 1

        # Zero auth/social/revocation/logout records leaked into tenant_db.
        for model in (
            PinnedMember,
            PinnedIdentifier,
            PinnedToken,
            PinnedSocial,
            PinnedRevokedJWT,
            PinnedLogoutJTI,
        ):
            assert (
                await model.get_pymongo_collection(tenant_db).count_documents(
                    {}
                )
                == 0
            )
            assert (
                await model.get_pymongo_collection(auth_db).count_documents({})
                >= 1
            )
        assert await auth.lookup(provider_session.token) is None


async def test_uninitialized_auth_and_mfa_realm_raise_setup_errors() -> None:
    unbound_auth = Auth(
        user_model=UnboundMember,
        identifier_model=PinnedIdentifier,
        token_model=PinnedToken,
        mfa=MFARealm.disabled(),
    )
    with pytest.raises(CollectionNotInitializedError) as auth_err:
        await unbound_auth.find_user("email", "nobody@example.com")
    assert "UnboundMember" in str(auth_err.value)

    unbound_realm = MFARealm.required(factor_model=UnboundFactor)
    with pytest.raises(AuthSetupError) as realm_err:
        await unbound_realm.enrolled(UnboundMember.model_construct())
    assert "UnboundFactor" in str(realm_err.value)
    assert "init_beanie" in (realm_err.value.beanie_hint or "")

"""Arbitrary User _id types (PydanticObjectId, UUID, int, str) across the full Auth lifecycle."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import struct
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import Field

from beanie.auth import (
    MFA,
    AccessRefresh,
    Auth,
    Backend,
    BearerTransport,
    CookieTransport,
    Factor,
    Identifier,
    Identifiers,
    IdentifyReason,
    ImportedUser,
    Issued,
    JWTStrategy,
    LinkPolicy,
    MFARealm,
    PasskeyChallenge,
    PasskeyCredential,
    PasskeySettings,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    RevokedJWT,
    Secrets,
    Session,
    SessionStrategy,
    Signer,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    TokenStrategy,
    UsedLogoutToken,
    User,
    import_users,
)
from beanie.auth.oauth import LogoutRequest, OAuthService
from beanie.exceptions import PasskeyError
from beanie.fields import PydanticObjectId
from tests.support.auth_providers import (
    DEFAULT_ISSUER,
    DEFAULT_START,
    hs256_token,
    secret_jwt_config,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
NEW_PASSWORD = "another long enough password"
SECRET = "a-secret-of-at-least-thirty-two-bytes!"
RP_ID = "example.com"
ORIGIN = "https://example.com"
NOW = int(DEFAULT_START.timestamp())
HS256_HEADER = {"alg": "HS256", "typ": "at+jwt"}


class ObjectIdAccount(User):
    class Settings:
        name = "arb_id_objectid_users"


class UuidAccount(User):
    id: UUID = Field(default_factory=uuid4)

    class Settings:
        name = "arb_id_uuid_users"


class IntAccount(User):
    id: int

    class Settings:
        name = "arb_id_int_users"


class SlugAccount(User):
    id: str

    class Settings:
        name = "arb_id_slug_users"


class AccountIdentifier(Identifier):
    class Settings:
        name = "arb_id_identifiers"
        indexes = Identifier.Settings.indexes


class AccountToken(Token):
    class Settings:
        name = "arb_id_tokens"
        indexes = Token.Settings.indexes


class AccountSocial(SocialAccount):
    class Settings:
        name = "arb_id_socials"
        indexes = SocialAccount.Settings.indexes


class AccountRevokedJwt(RevokedJWT):
    class Settings:
        name = "arb_id_revoked_jwts"
        indexes = RevokedJWT.Settings.indexes


class AccountUsedLogoutToken(UsedLogoutToken):
    class Settings:
        name = "arb_id_used_logout_tokens"
        indexes = UsedLogoutToken.Settings.indexes


class AccountFactor(Factor):
    class Settings:
        name = "arb_id_factors"
        indexes = Factor.Settings.indexes


class AccountRecoveryCode(RecoveryCode):
    class Settings:
        name = "arb_id_recovery_codes"
        indexes = RecoveryCode.Settings.indexes


class AccountPasskey(PasskeyCredential):
    class Settings:
        name = "arb_id_passkeys"
        indexes = PasskeyCredential.Settings.indexes


class AccountPasskeyChallenge(PasskeyChallenge):
    class Settings:
        name = "arb_id_passkey_challenges"
        indexes = PasskeyChallenge.Settings.indexes


@dataclass(frozen=True, slots=True)
class IdCase:
    label: str
    user_model: type[User]
    expected_type: type[Any]
    initial_id: Any
    second_id: Any
    equivalent_import_id: Any
    bad_subject: str
    has_default_id: bool


ID_CASES = [
    IdCase(
        label="objectid",
        user_model=ObjectIdAccount,
        expected_type=PydanticObjectId,
        initial_id=PydanticObjectId("507f1f77bcf86cd799439011"),
        second_id=PydanticObjectId("507f1f77bcf86cd799439022"),
        equivalent_import_id="507f1f77bcf86cd799439011",
        bad_subject="not-an-objectid",
        has_default_id=True,
    ),
    IdCase(
        label="uuid",
        user_model=UuidAccount,
        expected_type=UUID,
        initial_id=UUID("12345678-1234-5678-1234-567812345678"),
        second_id=UUID("87654321-4321-8765-4321-876543218765"),
        equivalent_import_id="12345678-1234-5678-1234-567812345678".upper(),
        bad_subject="not-a-valid-uuid",
        has_default_id=True,
    ),
    IdCase(
        label="int-positive",
        user_model=IntAccount,
        expected_type=int,
        initial_id=42,
        second_id=99,
        equivalent_import_id="42",
        bad_subject="not-an-integer",
        has_default_id=False,
    ),
    IdCase(
        label="int-zero",
        user_model=IntAccount,
        expected_type=int,
        initial_id=0,
        second_id=1,
        equivalent_import_id="0",
        bad_subject="not-an-integer",
        has_default_id=False,
    ),
    IdCase(
        label="str-slug",
        user_model=SlugAccount,
        expected_type=str,
        initial_id="usr_alice-42",
        second_id="usr_bob-99",
        equivalent_import_id="usr_alice-42",
        bad_subject="",
        has_default_id=False,
    ),
    IdCase(
        label="str-numeric-and-uuid-shaped",
        user_model=SlugAccount,
        expected_type=str,
        initial_id="42",
        second_id="12345678-1234-5678-1234-567812345678",
        equivalent_import_id="42",
        bad_subject="",
        has_default_id=False,
    ),
]


class Clock:
    def __init__(self, start: datetime = DEFAULT_START) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


class FakeProvider:
    redirect = True
    logout = True

    def __init__(self, name: str = "google") -> None:
        self.name = name
        self.known: dict[str, ProviderIdentity] = {}
        self.logouts: dict[str, LogoutRequest] = {}

    def add(self, code: str, **fields: Any) -> None:
        values: dict[str, Any] = {"provider": self.name, "subject": code}
        self.known[code] = ProviderIdentity(**{**values, **fields})

    def add_logout(self, token: str, request: LogoutRequest) -> None:
        self.logouts[token] = request

    async def start(self, redirect_uri: str) -> Any:
        await asyncio.sleep(0)
        return {"url": redirect_uri}

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        await asyncio.sleep(0)
        return self.known.get(proof)

    async def logout_request(self, token: str) -> LogoutRequest:
        await asyncio.sleep(0)
        return self.logouts[token]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _totp_now(secret: str, clock: Clock, shift: int = 0) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30 + shift
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


class SoftwareAuthenticator:
    """Real ECDSA P-256 WebAuthn software authenticator for end-to-end passkey tests."""

    def __init__(self) -> None:
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        public_numbers = self.private_key.public_key().public_numbers()
        x_bytes = public_numbers.x.to_bytes(32, "big")
        y_bytes = public_numbers.y.to_bytes(32, "big")
        self.cose_public_key: bytes = cbor2.dumps(
            {1: 2, 3: -7, -1: 1, -2: x_bytes, -3: y_bytes}
        )
        self.credential_id: bytes = hashlib.sha256(x_bytes + y_bytes).digest()
        self.sign_count: int = 0

    @property
    def credential_id_b64(self) -> str:
        return _b64url(self.credential_id)

    def register(self, options: dict[str, Any]) -> dict[str, Any]:
        rp_id_hash = hashlib.sha256(
            options["rp"]["id"].encode("utf-8")
        ).digest()
        flags = 0x40 | 0x01 | 0x04  # AT + UP + UV
        attested_credential_data = (
            bytes(16)
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self.cose_public_key
        )
        auth_data = (
            rp_id_hash
            + bytes([flags])
            + struct.pack(">I", self.sign_count)
            + attested_credential_data
        )
        attestation_object = cbor2.dumps(
            {"fmt": "none", "attStmt": {}, "authData": auth_data}
        )
        client_data_json = json.dumps(
            {
                "type": "webauthn.create",
                "challenge": options["challenge"],
                "origin": ORIGIN,
            }
        ).encode("utf-8")
        return {
            "id": self.credential_id_b64,
            "rawId": self.credential_id_b64,
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data_json),
                "attestationObject": _b64url(attestation_object),
                "transports": ["internal"],
            },
        }

    def authenticate(self, options: dict[str, Any]) -> dict[str, Any]:
        self.sign_count += 1
        rp_id_hash = hashlib.sha256(options["rpId"].encode("utf-8")).digest()
        flags = 0x01 | 0x04  # UP + UV
        auth_data = (
            rp_id_hash + bytes([flags]) + struct.pack(">I", self.sign_count)
        )
        client_data_json = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": options["challenge"],
                "origin": ORIGIN,
            }
        ).encode("utf-8")
        client_data_hash = hashlib.sha256(client_data_json).digest()
        signature = self.private_key.sign(
            auth_data + client_data_hash, ec.ECDSA(hashes.SHA256())
        )
        return {
            "id": self.credential_id_b64,
            "rawId": self.credential_id_b64,
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data_json),
                "authenticatorData": _b64url(auth_data),
                "signature": _b64url(signature),
            },
        }


def session_cookie(token: str) -> RequestInfo:
    return RequestInfo(cookies={"beanie_session": token})


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


def make_auth(
    case: IdCase,
    clock: Clock,
    *,
    mfa_realm: MFARealm | None = None,
    provider: FakeProvider | None = None,
    social_id: Any = None,
) -> Auth[Any]:
    social_settings: SocialSettings | None = None
    if provider is not None:
        social_fields = (
            (lambda _identity: {"id": social_id})
            if social_id is not None
            else None
        )
        social_settings = SocialSettings(
            social_model=AccountSocial,
            logout_jti_model=AccountUsedLogoutToken,
            authenticators=[provider],
            link_policy=LinkPolicy(create=True, link_by_email=True),
            social_fields=social_fields,
        )
    return Auth(
        user_model=case.user_model,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        clock=clock,
        secrets=Secrets(current=SECRET),
        social=social_settings,
        tokens=TokenSettings(
            jwt=secret_jwt_config(),
            jwt_revoked_model=AccountRevokedJwt,
            policies={
                "web": Session(),
                "mobile": AccessRefresh(access_format="jwt"),
            },
            backends=[
                Backend(CookieTransport("beanie_session"), SessionStrategy()),
                Backend(BearerTransport(), JWTStrategy()),
                Backend(BearerTransport(), TokenStrategy()),
            ],
        ),
        mfa=mfa_realm or MFARealm.disabled(),
    )


@pytest.mark.parametrize("case", ID_CASES, ids=lambda c: c.label)
async def test_register_authenticate_and_opaque_session_lifecycle(
    case: IdCase,
) -> None:
    clock = Clock()
    auth = make_auth(case, clock)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=PASSWORD,
            id=case.initial_id,
        )
        assert type(user.id) is case.expected_type
        assert user.id == case.initial_id

        by_email = await auth.find_user("email", "alice@example.com")
        assert by_email is not None
        assert type(by_email.id) is case.expected_type
        assert by_email.id == case.initial_id

        by_id = await auth.find_user_by_id(case.initial_id)
        assert by_id is not None
        assert type(by_id.id) is case.expected_type
        assert by_id.id == case.initial_id

        authed = await auth.authenticate("alice@example.com", PASSWORD)
        assert authed is not None
        assert type(authed.id) is case.expected_type
        assert authed.id == case.initial_id

        issued = await auth.login(user, policy="web")
        assert isinstance(issued, Issued)

        identified = await auth.identify(session_cookie(issued.token))
        assert identified.principal is not None
        assert type(identified.principal.user.id) is case.expected_type
        assert identified.principal.user.id == case.initial_id

        stored_tokens = await auth.tokens(user)
        assert len(stored_tokens) == 1
        assert type(stored_tokens[0].user_id) is case.expected_type
        assert stored_tokens[0].user_id == case.initial_id
        dumped_py = stored_tokens[0].model_dump()
        assert type(dumped_py["user_id"]) is case.expected_type
        assert dumped_py["user_id"] == case.initial_id
        dumped_json = json.loads(stored_tokens[0].model_dump_json())
        assert dumped_json["user_id"] == (
            case.initial_id
            if isinstance(case.initial_id, int)
            else str(case.initial_id)
        )

        await auth.revoke_all(user)
        after_revoke = await auth.identify(session_cookie(issued.token))
        assert after_revoke.principal is None
        assert after_revoke.reason is IdentifyReason.INVALID


@pytest.mark.parametrize("case", ID_CASES, ids=lambda c: c.label)
async def test_jwt_access_refresh_revoke_and_malformed_sub(
    case: IdCase,
) -> None:
    clock = Clock()
    auth = make_auth(case, clock)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=PASSWORD,
            id=case.initial_id,
        )
        issued = await auth.login(user, policy="mobile")
        assert isinstance(issued, Issued)
        assert issued.refresh_token is not None

        identified = await auth.identify(bearer(issued.token))
        assert identified.principal is not None
        assert identified.principal.method == "jwt"
        assert type(identified.principal.user.id) is case.expected_type
        assert identified.principal.user.id == case.initial_id

        principal = await auth.principal_for_jwt(issued.token)
        assert principal is not None
        assert type(principal.user.id) is case.expected_type
        assert principal.user.id == case.initial_id

        refreshed = await auth.refresh(issued.refresh_token)
        assert isinstance(refreshed, Issued)
        refreshed_principal = await auth.principal_for_jwt(refreshed.token)
        assert refreshed_principal is not None
        assert type(refreshed_principal.user.id) is case.expected_type
        assert refreshed_principal.user.id == case.initial_id

        revoked = await auth.revoke_jwt(refreshed.token)
        assert revoked is True
        after_revoke = await auth.identify(bearer(refreshed.token))
        assert after_revoke.principal is None
        assert after_revoke.reason is IdentifyReason.INVALID

        for idx, bad_sub in enumerate([case.bad_subject, 42, True, None, ""]):
            bad_jwt = hs256_token(
                HS256_HEADER,
                {
                    "iss": DEFAULT_ISSUER,
                    "sub": bad_sub,
                    "aud": "api",
                    "exp": NOW + 900,
                    "iat": NOW,
                    "jti": f"bad-sub-jti-{idx}",
                    "client_id": "mobile",
                },
            )
            bad_identified = await auth.identify(bearer(bad_jwt))
            assert bad_identified.principal is None
            assert bad_identified.reason is IdentifyReason.INVALID
            assert await auth.principal_for_jwt(bad_jwt) is None


@pytest.mark.parametrize("case", ID_CASES, ids=lambda c: c.label)
async def test_signed_links_verify_reset_and_malformed_subject(
    case: IdCase,
) -> None:
    clock = Clock()
    auth = make_auth(case, clock)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=PASSWORD,
            id=case.initial_id,
        )

        magic = auth.issue_link(
            user,
            "magic",
            ttl=timedelta(minutes=15),
            data={"next": "/dashboard"},
        )
        read = await auth.read_link(magic, "magic")
        assert read is not None
        found_user, data = read
        assert type(found_user.id) is case.expected_type
        assert found_user.id == case.initial_id
        assert data == {"next": "/dashboard"}

        link_user = await auth.user_for_link(magic, "magic")
        assert link_user is not None
        assert type(link_user.id) is case.expected_type
        assert link_user.id == case.initial_id

        verify_link = auth.issue_verify_link(
            user, "email", "alice@example.com"
        )
        verified = await auth.verify_identifier(verify_link)
        assert verified is not None
        assert type(verified.user_id) is case.expected_type
        assert verified.user_id == case.initial_id
        assert verified.verified_at is not None
        assert verified.verified_at.replace(tzinfo=UTC) == clock.now

        reset_link = auth.issue_link(
            user, "reset", ttl=timedelta(minutes=15), bind="password"
        )
        reset_user = await auth.reset_password(reset_link, NEW_PASSWORD)
        assert reset_user is not None
        assert type(reset_user.id) is case.expected_type
        assert reset_user.id == case.initial_id
        assert await auth.authenticate("alice@example.com", PASSWORD) is None
        reauthed = await auth.authenticate("alice@example.com", NEW_PASSWORD)
        assert reauthed is not None
        assert reauthed.id == case.initial_id

        bad_link = Signer(Secrets(current=SECRET)).sign(
            "magic",
            case.bad_subject,
            now=clock.now,
            ttl=timedelta(minutes=15),
        )
        assert await auth.read_link(bad_link, "magic") is None


@pytest.mark.parametrize("case", ID_CASES, ids=lambda c: c.label)
async def test_social_linking_provider_family_and_backchannel_jwt_revocation(
    case: IdCase,
) -> None:
    clock = Clock()
    provider = FakeProvider("google")
    provider.add("sub-linked", email="alice@example.com", email_verified=True)
    provider.add("sub-created", email="bob@example.com", email_verified=True)
    provider.add_logout(
        "logout-created-user",
        LogoutRequest(
            subject="sub-created",
            sid=None,
            jti="logout-jti-1",
            expires_at=(clock.now + timedelta(minutes=10)).timestamp(),
        ),
    )
    auth = make_auth(case, clock, provider=provider, social_id=case.second_id)
    oauth = OAuthService(auth, base_url="https://app.example")
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=PASSWORD,
            id=case.initial_id,
        )
        linked = await auth.link_account(
            user,
            ProviderIdentity(
                provider="google",
                subject="sub-linked",
                email="alice@example.com",
                email_verified=True,
            ),
        )
        assert type(linked.user_id) is case.expected_type
        assert linked.user_id == case.initial_id

        accounts = await auth.social_accounts(user)
        assert len(accounts) == 1
        assert type(accounts[0].user_id) is case.expected_type
        assert accounts[0].user_id == case.initial_id

        by_social = await auth.find_user_by_social("google", "sub-linked")
        assert by_social is not None
        assert type(by_social.id) is case.expected_type
        assert by_social.id == case.initial_id

        assert await auth.unlink_account(user, "google") is True
        assert await auth.social_accounts(user) == []

        created_login = await auth.login_with(
            "google", "sub-created", policy="mobile"
        )
        assert isinstance(created_login, Issued)

        identified = await auth.identify(bearer(created_login.token))
        assert identified.principal is not None
        assert type(identified.principal.user.id) is case.expected_type
        assert identified.principal.user.id == case.second_id

        created_user = identified.principal.user
        provider_jwt = await auth.login(
            created_user,
            policy="mobile",
            provider="google",
            provider_sid="sid-created-1",
        )
        assert isinstance(provider_jwt, Issued)
        before_logout = await auth.identify(bearer(provider_jwt.token))
        assert before_logout.principal is not None
        assert before_logout.principal.user.id == case.second_id

        ended = await oauth.backchannel_logout("google", "logout-created-user")
        assert ended >= 1

        after_logout = await auth.identify(bearer(provider_jwt.token))
        assert after_logout.principal is None
        assert after_logout.reason is IdentifyReason.INVALID

        assert await auth.revoke_jwt(created_login.token) is True
        after_revoke = await auth.identify(bearer(created_login.token))
        assert after_revoke.principal is None
        assert after_revoke.reason is IdentifyReason.INVALID


@pytest.mark.parametrize("case", ID_CASES, ids=lambda c: c.label)
async def test_mfa_totp_recovery_and_challenge_gate(case: IdCase) -> None:
    clock = Clock()
    auth = make_auth(
        case,
        clock,
        mfa_realm=MFARealm.required(factor_model=AccountFactor),
    )
    mfa: MFA[Any] = MFA(
        auth,
        issuer="Acme",
        factor_model=AccountFactor,
        recovery_model=AccountRecoveryCode,
    )
    async with init(*auth.models, AccountFactor, AccountRecoveryCode):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=PASSWORD,
            id=case.initial_id,
        )
        enrollment = await mfa.begin_totp(user, password=PASSWORD)
        codes = await mfa.confirm_totp(
            user, _totp_now(enrollment.secret, clock)
        )
        assert len(codes) > 0

        stored_factor = await AccountFactor.find_one({"user_id": user.id})
        assert stored_factor is not None
        assert type(stored_factor.user_id) is case.expected_type
        assert stored_factor.user_id == case.initial_id

        stored_codes = await AccountRecoveryCode.find(
            {"user_id": user.id}
        ).to_list()
        assert len(stored_codes) == len(codes)
        assert all(
            type(row.user_id) is case.expected_type
            and row.user_id == case.initial_id
            for row in stored_codes
        )

        clock.advance(seconds=30)
        assert (
            await mfa.verify(user, _totp_now(enrollment.secret, clock)) is True
        )

        challenge = await mfa.challenge(user, policy="web")
        clock.advance(seconds=30)
        finished = await mfa.finish(
            challenge, _totp_now(enrollment.secret, clock)
        )
        assert finished is not None
        finished_user, finished_policy, proof = finished
        assert type(finished_user.id) is case.expected_type
        assert finished_user.id == case.initial_id
        assert finished_policy == "web"
        assert await mfa.accepts(user, proof, policy="web") is True

        assert await mfa.verify(user, codes[0]) is True

        await mfa.disable(user, codes[1])
        assert await mfa.is_enrolled(user) is False


@pytest.mark.parametrize("case", ID_CASES, ids=lambda c: c.label)
async def test_passkeys_registration_authentication_isolation_and_removal(
    case: IdCase,
) -> None:
    clock = Clock()
    auth = make_auth(
        case,
        clock,
        mfa_realm=MFARealm.required(factor_model=AccountFactor),
    )
    mfa: MFA[Any] = MFA(
        auth,
        issuer="Acme",
        factor_model=AccountFactor,
        recovery_model=AccountRecoveryCode,
        passkeys=PasskeySettings(
            rp_id=RP_ID,
            origins=(ORIGIN,),
            credential_model=AccountPasskey,
            challenge_model=AccountPasskeyChallenge,
        ),
    )
    authenticator = SoftwareAuthenticator()
    async with init(
        *auth.models,
        AccountFactor,
        AccountRecoveryCode,
        AccountPasskey,
        AccountPasskeyChallenge,
    ):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=PASSWORD,
            id=case.initial_id,
        )
        other_user = await auth.register(
            identifiers={"email": "bob@example.com"},
            password=PASSWORD,
            id=case.second_id,
        )

        stolen_reg = await mfa.passkey_registration_begin(
            user, password=PASSWORD
        )
        stolen_reg_response = authenticator.register(stolen_reg.options)
        with pytest.raises(
            PasskeyError, match="different user"
        ) as wrong_challenge_owner:
            await mfa.passkey_registration_complete(
                other_user,
                handle=stolen_reg.handle,
                response=stolen_reg_response,
            )
        assert "active user" in (wrong_challenge_owner.value.beanie_hint or "")

        reg_options = await mfa.passkey_registration_begin(
            user, password=PASSWORD
        )
        reg_response = authenticator.register(reg_options.options)
        credential = await mfa.passkey_registration_complete(
            user,
            handle=reg_options.handle,
            response=reg_response,
            name="Primary Key",
        )
        assert type(credential.user_id) is case.expected_type
        assert credential.user_id == case.initial_id

        listed = await mfa.passkey_list(user)
        assert len(listed) == 1
        assert type(listed[0].user_id) is case.expected_type
        assert listed[0].user_id == case.initial_id

        other_authenticator = SoftwareAuthenticator()
        other_reg = await mfa.passkey_registration_begin(
            other_user, password=PASSWORD
        )
        await mfa.passkey_registration_complete(
            other_user,
            handle=other_reg.handle,
            response=other_authenticator.register(other_reg.options),
            name="Other Key",
        )

        other_auth_options = await mfa.passkey_authentication_begin(
            user=other_user
        )
        other_auth_response = authenticator.authenticate(
            other_auth_options.options
        )
        with pytest.raises(
            PasskeyError, match="does not belong to this user"
        ) as wrong_cred_owner:
            await mfa.passkey_authentication_complete(
                handle=other_auth_options.handle,
                response=other_auth_response,
                user=other_user,
            )
        assert "active user" in (wrong_cred_owner.value.beanie_hint or "")

        zero_bound_options = await mfa.passkey_authentication_begin(user=user)
        with pytest.raises(
            PasskeyError, match="does not belong to this user"
        ) as falsy_user_wrong_cred:
            await mfa.passkey_authentication_complete(
                handle=zero_bound_options.handle,
                response=other_authenticator.authenticate(
                    zero_bound_options.options
                ),
                user=user,
            )
        assert "active user" in (falsy_user_wrong_cred.value.beanie_hint or "")

        bound_options = await mfa.passkey_authentication_begin(user=user)
        bound_response = authenticator.authenticate(bound_options.options)
        bound_result = await mfa.passkey_authentication_complete(
            handle=bound_options.handle,
            response=bound_response,
            user=user,
        )
        assert type(bound_result.user.id) is case.expected_type
        assert bound_result.user.id == case.initial_id

        discoverable_options = await mfa.passkey_authentication_begin()
        discoverable_response = authenticator.authenticate(
            discoverable_options.options
        )
        discoverable_result = await mfa.passkey_authentication_complete(
            handle=discoverable_options.handle,
            response=discoverable_response,
        )
        assert type(discoverable_result.user.id) is case.expected_type
        assert discoverable_result.user.id == case.initial_id

        assert (
            await mfa.passkey_remove(
                user, credential.credential_id, password=PASSWORD
            )
            is True
        )
        assert await mfa.passkey_list(user) == []


@pytest.mark.parametrize("case", ID_CASES, ids=lambda c: c.label)
async def test_import_users_with_arbitrary_id_types(case: IdCase) -> None:
    clock = Clock()
    auth = make_auth(case, clock)
    async with init(*auth.models):
        record = ImportedUser(
            id=case.initial_id,
            identifiers={"email": "alice@example.com"},
        )
        first = await import_users(auth, [record], keep_ids=True)
        assert first.created == 1
        assert first.skipped == 0
        assert first.failed == []

        found = await auth.find_user_by_id(case.initial_id)
        assert found is not None
        assert type(found.id) is case.expected_type
        assert found.id == case.initial_id

        equivalent = ImportedUser(
            id=case.equivalent_import_id,
            identifiers={"email": "alice@example.com"},
        )
        second = await import_users(auth, [equivalent], keep_ids=True)
        assert second.created == 0
        assert second.skipped == 1
        assert second.failed == []

        conflict = ImportedUser(
            id=case.second_id,
            identifiers={"email": "alice@example.com"},
        )
        third = await import_users(auth, [conflict], keep_ids=True)
        assert third.created == 0
        assert third.skipped == 0
        assert len(third.failed) == 1
        assert third.failed[0].code == "identifier_taken"
        assert "alice@example.com" in third.failed[0].message
        assert "another user" in third.failed[0].message

        if case.bad_subject:
            bad_id_conflict = ImportedUser(
                id=case.bad_subject,
                identifiers={"email": "alice@example.com"},
            )
            bad_report = await import_users(
                auth, [bad_id_conflict], keep_ids=True
            )
            assert bad_report.created == 0
            assert bad_report.skipped == 0
            assert len(bad_report.failed) == 1
            assert bad_report.failed[0].code == "identifier_taken"

        if case.has_default_id:
            generated = ImportedUser(
                id=case.second_id,
                identifiers={"email": "charlie@example.com"},
            )
            fourth = await import_users(auth, [generated], keep_ids=False)
            assert fourth.created == 1
            assert fourth.failed == []
            charlie = await auth.find_user("email", "charlie@example.com")
            assert charlie is not None
            assert type(charlie.id) is case.expected_type
            assert charlie.id != case.second_id

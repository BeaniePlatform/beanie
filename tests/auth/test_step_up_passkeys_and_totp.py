"""Step-up proof on asking sessions for TOTP, passkey registration/removal, and confirm_presence."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import struct
from datetime import UTC, datetime, timedelta
from typing import Any

import cbor2
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from beanie.auth import (
    MFA,
    AccessRefresh,
    Auth,
    AuthResult,
    Backend,
    BearerTransport,
    CookieTransport,
    Factor,
    Identifier,
    Identifiers,
    JWTConfig,
    JWTStrategy,
    LoginThrottle,
    MFARealm,
    PasskeyChallenge,
    PasskeyCredential,
    PasskeySettings,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    Secrets,
    Session,
    SessionStrategy,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.keys import KeyRing, SigningKey
from beanie.exceptions import (
    LastSignInMethodError,
    ReauthenticationRequiredError,
    TooManyAttemptsError,
)
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

START = datetime(2090, 2, 1, 10, 0, 0, tzinfo=UTC)
PASSWORD = "a-strong-unique-step-up-password-42"
WRONG_PASSWORD = "a-completely-wrong-password-99"
SECRET = "s" * 40
RP_ID = "example.com"
ORIGIN = "https://example.com"


class StepUpAccount(User):
    class Settings:
        name = "step_up_accounts"


class StepUpIdentifier(Identifier):
    class Settings:
        name = "step_up_identifiers"
        indexes = Identifier.Settings.indexes


class StepUpToken(Token):
    class Settings:
        name = "step_up_tokens"
        indexes = Token.Settings.indexes


class StepUpSocial(SocialAccount):
    class Settings:
        name = "step_up_social_accounts"
        indexes = SocialAccount.Settings.indexes


class FakeProvider:
    """Minimal real Authenticator implementation for linked social account tests."""

    def __init__(self, name: str = "google") -> None:
        self.name = name
        self.known: dict[str, ProviderIdentity] = {}

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        await asyncio.sleep(0)
        return self.known.get(proof)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _totp_code(secret: str, clock: Clock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    counter = int(clock().timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (
        struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    ) % 1_000_000
    return f"{code:06d}"


class SoftwareAuthenticator:
    """Minimal ECDSA P-256 WebAuthn authenticator producing real attestation objects."""

    def __init__(self, credential_id: bytes | None = None) -> None:
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        public_numbers = self.private_key.public_key().public_numbers()
        x_bytes = public_numbers.x.to_bytes(32, "big")
        y_bytes = public_numbers.y.to_bytes(32, "big")
        self.cose_public_key: bytes = cbor2.dumps(
            {1: 2, 3: -7, -1: 1, -2: x_bytes, -3: y_bytes}
        )
        self.credential_id: bytes = (
            credential_id or hashlib.sha256(x_bytes + y_bytes).digest()
        )

    @property
    def credential_id_b64(self) -> str:
        return _b64url(self.credential_id)

    def register(self, options: dict[str, Any]) -> dict[str, Any]:
        rp_id = str(options["rp"]["id"])
        rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
        flags = 0x40 | 0x01 | 0x04  # AT + UP + UV
        aaguid = bytes(16)
        attested_credential_data = (
            aaguid
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self.cose_public_key
        )
        auth_data = (
            rp_id_hash
            + bytes([flags])
            + struct.pack(">I", 0)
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


def _assert_reauth_password(
    exc_info: pytest.ExceptionInfo[ReauthenticationRequiredError],
) -> None:
    msg = str(exc_info.value).lower()
    hint = (exc_info.value.beanie_hint or "").lower()
    assert "password" in msg
    assert "password" in hint


def _assert_reauth_session(
    exc_info: pytest.ExceptionInfo[ReauthenticationRequiredError],
) -> None:
    msg = str(exc_info.value).lower()
    hint = (exc_info.value.beanie_hint or "").lower()
    assert "session" in msg
    assert "sign in" in hint


def _assert_too_many_attempts(
    exc_info: pytest.ExceptionInfo[TooManyAttemptsError],
) -> None:
    msg = str(exc_info.value).lower()
    hint = (exc_info.value.beanie_hint or "").lower()
    assert "too many attempts" in msg
    assert "wait" in hint
    assert "try again" in hint


def _assert_last_sign_in_method(
    exc_info: pytest.ExceptionInfo[LastSignInMethodError],
) -> None:
    msg = str(exc_info.value).lower()
    hint = (exc_info.value.beanie_hint or "").lower()
    assert "only way" in msg or "last" in msg
    assert "password" in hint or "link" in hint or "another" in hint


def _make_auth(
    clock: Clock,
    *,
    throttle: LoginThrottle | None = None,
    authenticators: list[Any] | None = None,
) -> tuple[Auth[StepUpAccount], MFA[StepUpAccount]]:
    auth = Auth(
        user_model=StepUpAccount,
        identifier_model=StepUpIdentifier,
        token_model=StepUpToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        throttle=throttle or LoginThrottle(per_user=10, per_address=1000),
        secrets=Secrets(current=SECRET),
        mfa=MFARealm.required(),
        social=SocialSettings(
            social_model=StepUpSocial,
            authenticators=authenticators or [],
        ),
        tokens=TokenSettings(
            jwt=JWTConfig(
                keys=KeyRing(SigningKey.generate(kid="step-up-k1")),
                issuer="https://example.com",
                audience="api",
            ),
            policies={
                "web": Session(
                    idle=timedelta(hours=2), absolute=timedelta(days=14)
                ),
                "mobile": AccessRefresh(
                    access_format="jwt",
                    access_ttl=timedelta(hours=1),
                    refresh_ttl=timedelta(days=14),
                ),
            },
            backends=[
                Backend(CookieTransport("session"), SessionStrategy()),
                Backend(BearerTransport(), JWTStrategy()),
            ],
        ),
    )
    mfa: MFA[StepUpAccount] = MFA(
        auth,
        issuer="Acme",
        passkeys=PasskeySettings(rp_id=RP_ID, origins=[ORIGIN]),
    )
    return auth, mfa


async def _session_principal(
    auth: Auth[StepUpAccount], token_secret: str
) -> AuthResult[StepUpAccount]:
    identified = await auth.identify(
        RequestInfo(cookies={"session": token_secret})
    )
    assert identified.principal is not None
    return identified.principal


async def _bearer_principal(
    auth: Auth[StepUpAccount], token_secret: str
) -> AuthResult[StepUpAccount]:
    identified = await auth.identify(
        RequestInfo(headers={"authorization": f"Bearer {token_secret}"})
    )
    assert identified.principal is not None
    return identified.principal


# -- S1-011: passkey_registration_begin step-up ------------------------------


async def test_passkey_registration_begin_requires_password_for_password_user() -> (
    None
):
    async with init(
        StepUpAccount,
        StepUpIdentifier,
        StepUpToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        clock = Clock()
        auth, mfa = _make_auth(
            clock,
            throttle=LoginThrottle(
                per_user=3,
                per_address=1000,
                clock=lambda: clock().timestamp(),
            ),
        )
        ann = await auth.register(
            identifiers={"email": "ann-pk-pw@example.com"}, password=PASSWORD
        )
        fresh_issued = await auth.login(ann, policy="web")
        fresh_principal = await _session_principal(auth, fresh_issued.token)

        # Missing password is refused with message + hint and creates no challenge.
        with pytest.raises(ReauthenticationRequiredError) as missing:
            await mfa.passkey_registration_begin(ann)
        _assert_reauth_password(missing)
        assert await PasskeyChallenge.find_all().count() == 0

        # A fresh principal MUST NOT bypass the password requirement for a password user.
        with pytest.raises(ReauthenticationRequiredError) as bypass:
            await mfa.passkey_registration_begin(
                ann, principal=fresh_principal
            )
        _assert_reauth_password(bypass)

        # Wrong password counts toward throttling and triggers TooManyAttemptsError.
        with pytest.raises(ReauthenticationRequiredError) as wrong:
            await mfa.passkey_registration_begin(ann, password=WRONG_PASSWORD)
        _assert_reauth_password(wrong)
        with pytest.raises(TooManyAttemptsError) as throttled:
            await mfa.passkey_registration_begin(ann, password=PASSWORD)
        _assert_too_many_attempts(throttled)

        # After throttle window passes, valid password succeeds and stores credential.
        clock.advance(3600)
        begin = await mfa.passkey_registration_begin(ann, password=PASSWORD)
        assert begin.handle
        device = SoftwareAuthenticator()
        cred = await mfa.passkey_registration_complete(
            ann,
            handle=begin.handle,
            response=device.register(begin.options),
            name="Laptop",
        )
        assert cred.credential_id == device.credential_id_b64
        assert len(await mfa.passkey_list(ann)) == 1


async def test_passkey_registration_begin_checks_asking_session_for_passwordless_user() -> (
    None
):
    async with init(
        StepUpAccount,
        StepUpIdentifier,
        StepUpToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        clock = Clock()
        auth, mfa = _make_auth(clock)
        ann = await auth.register(
            identifiers={"email": "ann-pk-nopw@example.com"}
        )
        bob = await auth.register(
            identifiers={"email": "bob-pk-nopw@example.com"}
        )

        # Session A (opaque) and JWT A created at t=0.
        issued_a = await auth.login(ann, policy="web")
        principal_a = await _session_principal(auth, issued_a.token)
        issued_jwt = await auth.login(ann, policy="mobile")
        jwt_principal = await _bearer_principal(auth, issued_jwt.token)

        # Without principal, even with fresh user.last_login, step-up fails.
        ann_refreshed = await StepUpAccount.get(ann.id)
        assert ann_refreshed is not None
        with pytest.raises(ReauthenticationRequiredError) as no_principal:
            await mfa.passkey_registration_begin(ann_refreshed)
        _assert_reauth_session(no_principal)

        # Fresh asking session A (opaque) and fresh JWT principal both succeed.
        assert (
            await mfa.passkey_registration_begin(
                ann_refreshed, principal=principal_a
            )
        ).handle
        assert (
            await mfa.passkey_registration_begin(
                ann_refreshed, principal=jwt_principal
            )
        ).handle

        # Advance 30 minutes so Session A and JWT A are stale (> RECENT_LOGIN),
        # then owner signs in on Session B (making user.last_login fresh!).
        clock.advance(30 * 60)
        issued_b = await auth.login(ann, policy="web")
        principal_b = await _session_principal(auth, issued_b.token)
        ann_after_b = await StepUpAccount.get(ann.id)
        assert ann_after_b is not None

        # Stale opaque Session A and stale JWT principal are STILL rejected.
        with pytest.raises(ReauthenticationRequiredError) as stale:
            await mfa.passkey_registration_begin(
                ann_after_b, principal=principal_a
            )
        _assert_reauth_session(stale)
        stale_jwt_principal = await _bearer_principal(auth, issued_jwt.token)
        with pytest.raises(ReauthenticationRequiredError) as stale_jwt:
            await mfa.passkey_registration_begin(
                ann_after_b, principal=stale_jwt_principal
            )
        _assert_reauth_session(stale_jwt)

        # Another user's fresh principal is rejected.
        bob_issued = await auth.login(bob, policy="web")
        bob_principal = await _session_principal(auth, bob_issued.token)
        with pytest.raises(ReauthenticationRequiredError) as wrong_user:
            await mfa.passkey_registration_begin(
                ann_after_b, principal=bob_principal
            )
        _assert_reauth_session(wrong_user)

        # Fresh asking session B succeeds.
        begin_b = await mfa.passkey_registration_begin(
            ann_after_b, principal=principal_b
        )
        assert begin_b.handle


# -- S1-012: passkey_remove step-up + last sign-in method guard --------------


async def test_passkey_remove_requires_password_for_password_user() -> None:
    async with init(
        StepUpAccount,
        StepUpIdentifier,
        StepUpToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        clock = Clock()
        auth, mfa = _make_auth(
            clock,
            throttle=LoginThrottle(
                per_user=3,
                per_address=1000,
                clock=lambda: clock().timestamp(),
            ),
        )
        ann = await auth.register(
            identifiers={"email": "ann-rm-pw@example.com"}, password=PASSWORD
        )
        begin = await mfa.passkey_registration_begin(ann, password=PASSWORD)
        device = SoftwareAuthenticator()
        cred = await mfa.passkey_registration_complete(
            ann,
            handle=begin.handle,
            response=device.register(begin.options),
            name="YubiKey",
        )
        assert await mfa.is_enrolled(ann) is True

        # Fresh session MUST NOT bypass password step-up for a password user.
        proof = mfa.proof_from_provider(ann, ["mfa"], policy="web")
        fresh_issued = await auth.login(ann, policy="web", second_factor=proof)
        fresh_principal = await _session_principal(auth, fresh_issued.token)

        with pytest.raises(ReauthenticationRequiredError) as missing:
            await mfa.passkey_remove(ann, cred.credential_id)
        _assert_reauth_password(missing)
        with pytest.raises(ReauthenticationRequiredError) as bypass:
            await mfa.passkey_remove(
                ann, cred.credential_id, principal=fresh_principal
            )
        _assert_reauth_password(bypass)
        with pytest.raises(ReauthenticationRequiredError) as wrong:
            await mfa.passkey_remove(
                ann, cred.credential_id, password=WRONG_PASSWORD
            )
        _assert_reauth_password(wrong)
        # 4th attempt hits throttle (3 failed attempts reserved).
        with pytest.raises(TooManyAttemptsError) as throttled:
            await mfa.passkey_remove(
                ann, cred.credential_id, password=PASSWORD
            )
        _assert_too_many_attempts(throttled)
        assert len(await mfa.passkey_list(ann)) == 1
        assert await mfa.is_enrolled(ann) is True

        # After throttle clears, valid password removes the passkey and clears enrollment.
        clock.advance(3600)
        assert (
            await mfa.passkey_remove(
                ann, cred.credential_id, password=PASSWORD
            )
            is True
        )
        assert await mfa.passkey_list(ann) == []
        assert await mfa.is_enrolled(ann) is False
        assert (
            await mfa.passkey_remove(
                ann, cred.credential_id, password=PASSWORD
            )
            is False
        )


async def test_passkey_remove_checks_asking_session_and_guards_last_sign_in_method() -> (
    None
):
    async with init(
        StepUpAccount,
        StepUpIdentifier,
        StepUpToken,
        StepUpSocial,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        clock = Clock()
        provider = FakeProvider("google")
        auth, mfa = _make_auth(clock, authenticators=[provider])
        ann = await auth.register(
            identifiers={"email": "ann-rm-nopw@example.com"}
        )
        bob = await auth.register(
            identifiers={"email": "bob-rm-nopw@example.com"}
        )

        issued_a = await auth.login(ann, policy="web")
        principal_a = await _session_principal(auth, issued_a.token)
        issued_jwt = await auth.login(ann, policy="mobile")

        # Register two passkeys using the fresh asking session.
        creds: list[PasskeyCredential] = []
        for label in ("Key 1", "Key 2"):
            b = await mfa.passkey_registration_begin(
                ann, principal=principal_a
            )
            dev = SoftwareAuthenticator()
            creds.append(
                await mfa.passkey_registration_complete(
                    ann,
                    handle=b.handle,
                    response=dev.register(b.options),
                    name=label,
                )
            )
            clock.advance(5)

        # Make Session A and JWT A stale, then sign in on Session B + fresh JWT B.
        clock.advance(30 * 60)
        proof_b = mfa.proof_from_provider(ann, ["mfa"], policy="web")
        issued_b = await auth.login(ann, policy="web", second_factor=proof_b)
        principal_b = await _session_principal(auth, issued_b.token)
        proof_jwt_b = mfa.proof_from_provider(ann, ["mfa"], policy="mobile")
        issued_jwt_b = await auth.login(
            ann, policy="mobile", second_factor=proof_jwt_b
        )
        fresh_jwt_principal = await _bearer_principal(auth, issued_jwt_b.token)
        stale_jwt_principal = await _bearer_principal(auth, issued_jwt.token)

        bob_issued = await auth.login(bob, policy="web")
        bob_principal = await _session_principal(auth, bob_issued.token)

        ann_refreshed = await StepUpAccount.get(ann.id)
        assert ann_refreshed is not None

        # Without principal, with stale opaque/JWT session, or with another user's
        # fresh session -> refused with session message + hint.
        with pytest.raises(ReauthenticationRequiredError) as no_principal:
            await mfa.passkey_remove(ann_refreshed, creds[0].credential_id)
        _assert_reauth_session(no_principal)
        with pytest.raises(ReauthenticationRequiredError) as stale:
            await mfa.passkey_remove(
                ann_refreshed, creds[0].credential_id, principal=principal_a
            )
        _assert_reauth_session(stale)
        with pytest.raises(ReauthenticationRequiredError) as stale_jwt:
            await mfa.passkey_remove(
                ann_refreshed,
                creds[0].credential_id,
                principal=stale_jwt_principal,
            )
        _assert_reauth_session(stale_jwt)
        with pytest.raises(ReauthenticationRequiredError) as wrong_user:
            await mfa.passkey_remove(
                ann_refreshed, creds[0].credential_id, principal=bob_principal
            )
        _assert_reauth_session(wrong_user)
        assert len(await mfa.passkey_list(ann_refreshed)) == 2

        # Fresh JWT principal removes the first passkey cleanly.
        assert (
            await mfa.passkey_remove(
                ann_refreshed,
                creds[0].credential_id,
                principal=fresh_jwt_principal,
            )
            is True
        )
        assert len(await mfa.passkey_list(ann_refreshed)) == 1

        # Removing a nonexistent credential_id when 1 passkey remains returns False
        # (never raises LastSignInMethodError).
        assert (
            await mfa.passkey_remove(
                ann_refreshed,
                "nonexistent-credential-id",
                principal=principal_b,
            )
            is False
        )
        assert len(await mfa.passkey_list(ann_refreshed)) == 1

        # Enrolling TOTP does NOT provide a standalone first-factor sign-in method:
        # removing the last passkey MUST still raise LastSignInMethodError.
        totp_enr = await mfa.begin_totp(ann_refreshed, principal=principal_b)
        await mfa.confirm_totp(
            ann_refreshed, _totp_code(totp_enr.secret, clock)
        )
        with pytest.raises(LastSignInMethodError) as last_method:
            await mfa.passkey_remove(
                ann_refreshed, creds[1].credential_id, principal=principal_b
            )
        _assert_last_sign_in_method(last_method)
        assert len(await mfa.passkey_list(ann_refreshed)) == 1

        # Once a linked SocialAccount exists, removing the last passkey SUCCEEDS.
        await auth.link_account(
            ann_refreshed,
            ProviderIdentity(
                provider="google",
                subject="ann-google-sub",
                email="ann-rm-nopw@example.com",
                email_verified=True,
            ),
        )
        assert (
            await mfa.passkey_remove(
                ann_refreshed, creds[1].credential_id, principal=principal_b
            )
            is True
        )
        assert await mfa.passkey_list(ann_refreshed) == []


# -- S1-014: begin_totp asking-session step-up (opaque session + JWT + pw) ---


async def test_begin_totp_rejects_old_session_other_user_and_password_bypass() -> (
    None
):
    async with init(
        StepUpAccount,
        StepUpIdentifier,
        StepUpToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        clock = Clock()
        auth, mfa = _make_auth(clock)
        ann = await auth.register(
            identifiers={"email": "ann-totp@example.com"}
        )
        bob = await auth.register(
            identifiers={"email": "bob-totp@example.com"}
        )
        pw_user = await auth.register(
            identifiers={"email": "pw-totp@example.com"}, password=PASSWORD
        )

        # Password user with a fresh principal and no password MUST still be refused.
        pw_issued = await auth.login(pw_user, policy="web")
        pw_principal = await _session_principal(auth, pw_issued.token)
        with pytest.raises(ReauthenticationRequiredError) as pw_bypass:
            await mfa.begin_totp(pw_user, principal=pw_principal)
        _assert_reauth_password(pw_bypass)

        # Session A created at t=0 for passwordless Ann.
        issued_a = await auth.login(ann, policy="web")
        principal_a = await _session_principal(auth, issued_a.token)

        # Advance 30 minutes (Session A is old, still valid), then owner signs in
        # on Session B so user.last_login is fresh.
        clock.advance(30 * 60)
        issued_b = await auth.login(ann, policy="web")
        principal_b = await _session_principal(auth, issued_b.token)
        bob_issued = await auth.login(bob, policy="web")
        bob_principal = await _session_principal(auth, bob_issued.token)

        ann_fresh = await StepUpAccount.get(ann.id)
        assert ann_fresh is not None

        # No principal -> refused even though user.last_login is fresh.
        with pytest.raises(ReauthenticationRequiredError) as no_principal:
            await mfa.begin_totp(ann_fresh)
        _assert_reauth_session(no_principal)

        # Stale asking session A -> refused even though user.last_login is fresh.
        with pytest.raises(ReauthenticationRequiredError) as stale:
            await mfa.begin_totp(ann_fresh, principal=principal_a)
        _assert_reauth_session(stale)

        # Another user's fresh principal -> refused.
        with pytest.raises(ReauthenticationRequiredError) as wrong_user:
            await mfa.begin_totp(ann_fresh, principal=bob_principal)
        _assert_reauth_session(wrong_user)

        # Fresh asking session B -> succeeds.
        enrollment = await mfa.begin_totp(ann_fresh, principal=principal_b)
        assert enrollment.secret


async def test_begin_totp_accepts_fresh_jwt_principal_and_rejects_stale_jwt_principal() -> (
    None
):
    async with init(
        StepUpAccount,
        StepUpIdentifier,
        StepUpToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        clock = Clock()
        auth, mfa = _make_auth(clock)
        ann = await auth.register(identifiers={"email": "ann-jwt@example.com"})

        # Fresh JWT issued at t=0.
        issued_jwt = await auth.login(ann, policy="mobile")
        jwt_principal = await _bearer_principal(auth, issued_jwt.token)

        enrollment = await mfa.begin_totp(ann, principal=jwt_principal)
        assert enrollment.secret

        # Advance 15 minutes so JWT iat is stale (> RECENT_LOGIN), while still
        # within the 1-hour JWT access_ttl; owner signs in elsewhere.
        clock.advance(15 * 60)
        await auth.login(ann, policy="web")
        ann_fresh = await StepUpAccount.get(ann.id)
        assert ann_fresh is not None

        stale_jwt_principal = await _bearer_principal(auth, issued_jwt.token)
        with pytest.raises(ReauthenticationRequiredError) as stale:
            await mfa.begin_totp(ann_fresh, principal=stale_jwt_principal)
        _assert_reauth_session(stale)


# -- S1-V01: confirm_presence asking-session check & docs --------------------


async def test_confirm_presence_checks_asking_session_jwt_and_password_bypass() -> (
    None
):
    async with init(
        StepUpAccount,
        StepUpIdentifier,
        StepUpToken,
        Factor,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        clock = Clock()
        auth, _ = _make_auth(clock)
        ann = await auth.register(
            identifiers={"email": "ann-presence@example.com"}
        )
        bob = await auth.register(
            identifiers={"email": "bob-presence@example.com"}
        )
        pw_user = await auth.register(
            identifiers={"email": "pw-presence@example.com"}, password=PASSWORD
        )

        # Password user with a fresh principal and no password MUST still be refused.
        pw_issued = await auth.login(pw_user, policy="web")
        pw_principal = await _session_principal(auth, pw_issued.token)
        with pytest.raises(ReauthenticationRequiredError) as pw_bypass:
            await auth.confirm_presence(pw_user, None, principal=pw_principal)
        _assert_reauth_password(pw_bypass)

        # Fresh opaque session and fresh JWT at t=0.
        issued_a = await auth.login(ann, policy="web")
        principal_a = await _session_principal(auth, issued_a.token)
        issued_jwt = await auth.login(ann, policy="mobile")
        fresh_jwt_principal = await _bearer_principal(auth, issued_jwt.token)
        await auth.confirm_presence(ann, None, principal=fresh_jwt_principal)

        # Advance 30 minutes so Session A and JWT A are stale; owner logs in on B.
        clock.advance(30 * 60)
        issued_b = await auth.login(ann, policy="web")
        principal_b = await _session_principal(auth, issued_b.token)
        bob_issued = await auth.login(bob, policy="web")
        bob_principal = await _session_principal(auth, bob_issued.token)
        stale_jwt_principal = await _bearer_principal(auth, issued_jwt.token)

        ann_fresh = await StepUpAccount.get(ann.id)
        assert ann_fresh is not None

        # Without principal -> refused even though user.last_login is fresh.
        with pytest.raises(ReauthenticationRequiredError) as missing:
            await auth.confirm_presence(ann_fresh, None)
        _assert_reauth_session(missing)

        # Stale opaque Session A and stale JWT A -> refused.
        with pytest.raises(ReauthenticationRequiredError) as stale:
            await auth.confirm_presence(ann_fresh, None, principal=principal_a)
        _assert_reauth_session(stale)
        with pytest.raises(ReauthenticationRequiredError) as stale_jwt:
            await auth.confirm_presence(
                ann_fresh, None, principal=stale_jwt_principal
            )
        _assert_reauth_session(stale_jwt)

        # Another user's fresh session -> refused.
        with pytest.raises(ReauthenticationRequiredError) as wrong_user:
            await auth.confirm_presence(
                ann_fresh, None, principal=bob_principal
            )
        _assert_reauth_session(wrong_user)

        # Fresh asking session B -> succeeds.
        await auth.confirm_presence(ann_fresh, None, principal=principal_b)


def test_auth_docs_document_confirm_presence_and_passkey_step_up() -> None:
    sessions_text = (
        REPOSITORY / "docs" / "auth" / "sessions-and-tokens.md"
    ).read_text(encoding="utf-8")
    mfa_text = (REPOSITORY / "docs" / "auth" / "mfa-passkeys.md").read_text(
        encoding="utf-8"
    )
    # S1-V01: confirm_presence documented for own-password change and token creation,
    # including principal= for passwordless asking-session step-up.
    set_pw_idx = sessions_text.find("set_password(")
    assert set_pw_idx != -1
    set_pw_section = sessions_text[set_pw_idx : set_pw_idx + 2500]
    assert "confirm_presence" in set_pw_section
    assert "principal=" in set_pw_section

    create_token_idx = sessions_text.find("create_token(")
    assert create_token_idx != -1
    create_token_section = sessions_text[
        max(0, create_token_idx - 500) : create_token_idx + 1500
    ]
    assert "confirm_presence" in create_token_section

    # S1-014: begin_totp section documents asking-session principal= for passwordless users.
    begin_totp_idx = mfa_text.find("begin_totp(")
    assert begin_totp_idx != -1
    begin_totp_section = mfa_text[
        max(0, begin_totp_idx - 300) : begin_totp_idx + 1500
    ]
    assert "principal=" in begin_totp_section

    # S1-011 / S1-012: passkey section documents password=/principal= step-up and
    # clarifies that passkeys survive password changes unless explicitly removed.
    passkey_idx = mfa_text.find("passkey_registration_begin(")
    assert passkey_idx != -1
    passkey_section = mfa_text[passkey_idx : passkey_idx + 2500]
    assert "passkey_registration_begin(user, password=" in passkey_section
    assert "passkey_remove(user, credential_id, password=" in passkey_section
    assert "principal=" in passkey_section
    assert (
        "password change" in passkey_section.lower()
        or "set_password" in passkey_section
    )

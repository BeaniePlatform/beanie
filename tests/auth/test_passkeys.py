"""Passkeys (WebAuthn) registration, authentication (2FA and passwordless), Auth.login gate, listing, and removal."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import struct
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import ValidationError

import beanie.auth as auth_pkg
import beanie.exceptions as exc_pkg
from beanie.auth import (
    MFA,
    Auth,
    BasicStrategy,
    Credential,
    Factor,
    Identifier,
    Identifiers,
    IdentifyReason,
    Issued,
    LoginRefused,
    MFARealm,
    PasskeyAuthentication,
    PasskeyChallenge,
    PasskeyChallengeOptions,
    PasskeyCredential,
    PasskeySettings,
    RecoveryCode,
    RequestInfo,
    Secrets,
    Session,
    Token,
    TokenSettings,
    User,
)
from beanie.auth._amr import factors
from beanie.exceptions import (
    AuthSetupError,
    MFAStateError,
    PasskeyError,
    SecondFactorRequiredError,
)
from tests.support.database import init, server_dsn
from tests.support.process import IMPORT_BLOCKER, REPOSITORY, run_python

pytestmark = pytest.mark.feature

START = datetime(2090, 2, 1, 10, 0, 0, tzinfo=UTC)
SECRET = "p" * 40
RP_ID = "example.com"
ORIGIN = "https://example.com"
SECOND_ORIGIN = "https://app.example.com"
PASSWORD = "a long enough password"


class Member(User):
    class Settings:
        name = "passkey_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "passkey_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "passkey_tokens"
        indexes = Token.Settings.indexes


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class SoftwareAuthenticator:
    """Real ECDSA P-256 WebAuthn software authenticator producing genuine CBOR and DER signatures."""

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
        self.sign_count: int = 0

    @property
    def credential_id_b64(self) -> str:
        return _b64url(self.credential_id)

    def register(
        self,
        options: dict[str, Any],
        *,
        origin: str = ORIGIN,
        rp_id: str | None = None,
        challenge: str | None = None,
        user_present: bool = True,
        user_verified: bool = True,
        sign_count: int = 0,
        backup_eligible: bool = False,
        backup_state: bool = False,
        transports: list[str] | None = None,
    ) -> dict[str, Any]:
        self.sign_count = sign_count
        effective_rp_id = rp_id if rp_id is not None else options["rp"]["id"]
        rp_id_hash = hashlib.sha256(effective_rp_id.encode("utf-8")).digest()
        flags = 0x40  # AT
        if user_present:
            flags |= 0x01
        if user_verified:
            flags |= 0x04
        if backup_eligible:
            flags |= 0x08
        if backup_state:
            flags |= 0x10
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
            + struct.pack(">I", sign_count)
            + attested_credential_data
        )
        attestation_object = cbor2.dumps(
            {"fmt": "none", "attStmt": {}, "authData": auth_data}
        )
        effective_challenge = (
            challenge if challenge is not None else options["challenge"]
        )
        client_data_json = json.dumps(
            {
                "type": "webauthn.create",
                "challenge": effective_challenge,
                "origin": origin,
            }
        ).encode("utf-8")
        return {
            "id": self.credential_id_b64,
            "rawId": self.credential_id_b64,
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data_json),
                "attestationObject": _b64url(attestation_object),
                "transports": (
                    transports if transports is not None else ["internal"]
                ),
            },
        }

    def authenticate(
        self,
        options: dict[str, Any],
        *,
        origin: str = ORIGIN,
        rp_id: str | None = None,
        challenge: str | None = None,
        user_present: bool = True,
        user_verified: bool = True,
        sign_count: int | None = None,
        backup_eligible: bool = False,
        backup_state: bool = False,
        tamper_signature: bool = False,
    ) -> dict[str, Any]:
        if sign_count is None:
            self.sign_count += 1
            used_count = self.sign_count
        else:
            used_count = sign_count
        effective_rp_id = rp_id if rp_id is not None else options["rpId"]
        rp_id_hash = hashlib.sha256(effective_rp_id.encode("utf-8")).digest()
        flags = 0x00
        if user_present:
            flags |= 0x01
        if user_verified:
            flags |= 0x04
        if backup_eligible:
            flags |= 0x08
        if backup_state:
            flags |= 0x10
        auth_data = rp_id_hash + bytes([flags]) + struct.pack(">I", used_count)
        effective_challenge = (
            challenge if challenge is not None else options["challenge"]
        )
        client_data_json = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": effective_challenge,
                "origin": origin,
            }
        ).encode("utf-8")
        client_data_hash = hashlib.sha256(client_data_json).digest()
        signature = self.private_key.sign(
            auth_data + client_data_hash, ec.ECDSA(hashes.SHA256())
        )
        if tamper_signature:
            tampered = bytearray(signature)
            tampered[-1] ^= 0xFF
            signature = bytes(tampered)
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


def make_auth(clock: Clock) -> Auth[Member]:
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        mfa=MFARealm.required(),
    )


def make_settings(**overrides: Any) -> PasskeySettings:
    params: dict[str, Any] = {
        "rp_id": RP_ID,
        "origins": [ORIGIN],
    }
    params.update(overrides)
    return PasskeySettings(**params)


async def create_member(auth: Auth[Member], email: str) -> Member:
    return await auth.register(
        identifiers={"email": email}, password="a long enough password"
    )


# -- Public exports ----------------------------------------------------------


def test_passkey_public_names_exported() -> None:
    expected_auth = {
        "PasskeySettings",
        "PasskeyCredential",
        "PasskeyChallenge",
        "PasskeyChallengeOptions",
        "PasskeyAuthentication",
    }
    assert expected_auth <= set(auth_pkg.__all__)
    assert "PasskeyError" in exc_pkg.__all__


# -- PasskeySettings validation ----------------------------------------------


@pytest.mark.parametrize(
    "bad_rp_id",
    [
        pytest.param("", id="empty"),
        pytest.param("   ", id="whitespace"),
        pytest.param("https://example.com", id="scheme"),
        pytest.param("example.com/path", id="path"),
        pytest.param("example.com:8443", id="port"),
        pytest.param("example .com", id="inner-space"),
    ],
)
def test_passkey_settings_rejects_invalid_rp_id(bad_rp_id: str) -> None:
    with pytest.raises(ValidationError, match="rp_id"):
        PasskeySettings(rp_id=bad_rp_id, origins=[ORIGIN])


@pytest.mark.parametrize(
    "bad_origins",
    [
        pytest.param([], id="empty"),
        pytest.param("https://example.com", id="bare-string"),
        pytest.param([""], id="empty-entry"),
        pytest.param([" https://example.com "], id="padded-entry"),
        pytest.param(["http://example.com"], id="insecure-http"),
        pytest.param(["https://example.com/app"], id="origin-with-path"),
        pytest.param(["https://example.com?a=1"], id="origin-with-query"),
        pytest.param(["ftp://example.com"], id="non-http-scheme"),
        pytest.param(["not-a-url"], id="bare-text"),
    ],
)
def test_passkey_settings_rejects_invalid_origins(
    bad_origins: Any,
) -> None:
    with pytest.raises(ValidationError, match="origin"):
        PasskeySettings(rp_id=RP_ID, origins=bad_origins)


def test_passkey_settings_allows_https_and_localhost_http() -> None:
    settings = PasskeySettings(
        rp_id="localhost",
        origins=[
            "https://example.com",
            "https://app.example.com:8443",
            "http://localhost",
            "http://127.0.0.1",
        ],
    )
    assert settings.rp_id == "localhost"
    assert settings.origins == (
        "https://example.com",
        "https://app.example.com:8443",
        "http://localhost",
        "http://127.0.0.1",
    )


def test_passkey_settings_forbids_extra_and_is_frozen() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        PasskeySettings.model_validate(
            {"rp_id": RP_ID, "origins": [ORIGIN], "unknown": True}
        )
    settings: Any = make_settings()
    with pytest.raises(ValidationError, match="frozen"):
        settings.rp_id = "other.com"


@pytest.mark.parametrize(
    "bad_ttl",
    [
        pytest.param(timedelta(0), id="zero"),
        pytest.param(timedelta(seconds=-10), id="negative"),
    ],
)
def test_passkey_settings_rejects_non_positive_challenge_ttl(
    bad_ttl: timedelta,
) -> None:
    with pytest.raises(ValidationError, match="challenge_ttl"):
        make_settings(challenge_ttl=bad_ttl)


def test_passkey_settings_validators_raise_auth_setup_error_with_hint() -> (
    None
):
    from beanie.auth._passkeys import _validate_origin

    origin_cases: list[tuple[Any, str]] = [
        ("", "origin must be a non-empty origin URL"),
        (" https://example.com ", "origin must be a non-empty origin URL"),
        (123, "origin must be a non-empty origin URL"),
        ("not-a-url", "must include a host"),
        ("https://example.com/app", "must not include a path"),
        ("https://example.com?a=1", "must not include a path"),
        ("https://example.com#frag", "must not include a path"),
        ("http://example.com", "must use https"),
        ("ftp://example.com", "must use https"),
    ]
    for bad_origin, expected_msg in origin_cases:
        with pytest.raises(AuthSetupError, match=expected_msg) as origin_err:
            _validate_origin(bad_origin)
        assert isinstance(origin_err.value, ValueError)
        assert origin_err.value.beanie_hint is not None
        assert "https://" in origin_err.value.beanie_hint

    with pytest.raises(AuthSetupError, match="rp_id") as rp_err:
        PasskeySettings._check_rp_id("https://example.com")
    assert isinstance(rp_err.value, ValueError)
    assert rp_err.value.beanie_hint is not None
    assert "domain" in rp_err.value.beanie_hint

    with pytest.raises(AuthSetupError, match="non-empty sequence") as seq_err:
        PasskeySettings._check_origins("https://example.com")
    assert isinstance(seq_err.value, ValueError)
    assert seq_err.value.beanie_hint is not None
    assert (
        "sequence" in seq_err.value.beanie_hint
        or "list" in seq_err.value.beanie_hint
    )

    with pytest.raises(
        AuthSetupError, match="at least one origin"
    ) as empty_err:
        PasskeySettings._check_origins([])
    assert isinstance(empty_err.value, ValueError)
    assert empty_err.value.beanie_hint is not None
    assert "origin" in empty_err.value.beanie_hint

    with pytest.raises(AuthSetupError, match="positive timedelta") as ttl_err:
        PasskeySettings._check_challenge_ttl(timedelta(0))
    assert isinstance(ttl_err.value, ValueError)
    assert ttl_err.value.beanie_hint is not None
    assert "timedelta" in ttl_err.value.beanie_hint


# -- MFA setup checks --------------------------------------------------------


def test_mfa_rejects_non_passkey_settings_object() -> None:
    clock = Clock()
    auth = make_auth(clock)
    bad_passkeys: Any = "bad"
    with pytest.raises(AuthSetupError, match="PasskeySettings") as caught:
        MFA(auth, issuer="Acme", passkeys=bad_passkeys)
    assert "PasskeySettings" in (caught.value.beanie_hint or "")


async def test_passkey_methods_require_passkeys_configured() -> None:
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(auth, issuer="Acme")
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        user = await create_member(auth, "unconfigured@example.com")
        assert await mfa.is_enrolled(user) is False
        with pytest.raises(AuthSetupError, match="passkeys") as caught:
            await mfa.passkey_registration_begin(user)
        assert "PasskeySettings" in (caught.value.beanie_hint or "")

        with pytest.raises(AuthSetupError, match="passkeys") as caught_auth:
            await mfa.passkey_authentication_begin()
        assert "PasskeySettings" in (caught_auth.value.beanie_hint or "")


# -- Registration, 2FA login gate, and passwordless Auth.login ---------------


async def test_passkey_registration_2fa_gate_and_auth_login_happy_path() -> (
    None
):
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(auth, issuer="Acme", passkeys=make_settings())
    authenticator = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        user = await create_member(auth, "alice@example.com")

        # Before enrolling any passkey or TOTP, login succeeds without second_factor
        assert await mfa.is_enrolled(user) is False
        pre_issued = await auth.login(user, policy="web")
        assert isinstance(pre_issued, Issued)

        begin = await mfa.passkey_registration_begin(
            user, user_display_name="Alice Example", password=PASSWORD
        )
        assert isinstance(begin, PasskeyChallengeOptions)
        assert begin.handle
        assert begin.options["rp"]["id"] == RP_ID
        assert begin.options["rp"]["name"] == "Acme"
        assert begin.options["attestation"] == "none"
        assert begin.options["user"]["name"] == "alice@example.com"
        assert begin.options["user"]["displayName"] == "Alice Example"
        assert begin.options["user"]["id"]
        assert (
            begin.options["authenticatorSelection"]["userVerification"]
            == "required"
        )
        assert (
            begin.options["authenticatorSelection"]["residentKey"]
            == "required"
        )

        stored_challenge = await PasskeyChallenge.find_one(
            PasskeyChallenge.handle == begin.handle
        )
        assert stored_challenge is not None
        assert stored_challenge.used_at is None

        reg_response = authenticator.register(
            begin.options, sign_count=1, transports=["usb", "nfc"]
        )
        credential = await mfa.passkey_registration_complete(
            user,
            handle=begin.handle,
            response=reg_response,
            name="YubiKey 5",
        )
        assert isinstance(credential, PasskeyCredential)
        assert credential.user_id == user.id
        assert credential.credential_id == authenticator.credential_id_b64
        assert credential.name == "YubiKey 5"
        assert credential.sign_count == 1
        assert credential.transports == ["usb", "nfc"]
        assert credential.created_at == START
        assert credential.last_used_at is None

        # Enrolling a passkey (without TOTP) activates the Auth.login MFA gate
        assert await mfa.is_enrolled(user) is True
        assert await mfa.required(user) is True
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(user, policy="web")

        # Second registration excludes already-registered credential
        begin_second = await mfa.passkey_registration_begin(
            user, password=PASSWORD
        )
        excluded_ids = [
            item["id"] for item in begin_second.options["excludeCredentials"]
        ]
        assert authenticator.credential_id_b64 in excluded_ids

        # Authenticate as second factor (known user)
        clock.advance(30)
        auth_begin = await mfa.passkey_authentication_begin(user)
        assert isinstance(auth_begin, PasskeyChallengeOptions)
        assert auth_begin.options["rpId"] == RP_ID
        assert auth_begin.options["userVerification"] == "required"
        assert auth_begin.options["challenge"]
        allowed_ids = [
            item["id"] for item in auth_begin.options["allowCredentials"]
        ]
        assert allowed_ids == [authenticator.credential_id_b64]

        auth_response = authenticator.authenticate(auth_begin.options)
        result = await mfa.passkey_authentication_complete(
            handle=auth_begin.handle,
            response=auth_response,
            user=user,
        )
        assert isinstance(result, PasskeyAuthentication)
        assert result.user.id == user.id
        assert (
            result.credential.credential_id == authenticator.credential_id_b64
        )
        assert result.credential.sign_count == 2
        assert result.credential.last_used_at == START + timedelta(seconds=30)
        assert result.user_verified is True
        assert "hwk" in result.amr
        assert "user" in result.amr
        assert "mfa" in result.amr
        assert factors(result.amr) >= 2

        # Passkey authentication produces a single-use proof accepted by Auth.login
        proof = mfa.proof_from_provider(result.user, result.amr, policy="web")
        assert proof is not None
        issued = await auth.login(
            result.user, policy="web", second_factor=proof
        )
        assert isinstance(issued, Issued)
        identified = await auth.identify(
            RequestInfo(cookies={auth.cookie_name: issued.token})
        )
        assert identified.principal is not None
        assert identified.principal.user.id == user.id

        # Proof is single-use: replaying it is refused by Auth.login
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(result.user, policy="web", second_factor=proof)

        # Removing the last passkey (no TOTP) lifts the Auth.login MFA gate
        assert (
            await mfa.passkey_remove(
                user, credential.credential_id, password=PASSWORD
            )
            is True
        )
        assert await mfa.is_enrolled(user) is False
        post_issued = await auth.login(user, policy="web")
        assert isinstance(post_issued, Issued)


async def test_passkey_passwordless_discoverable_login_and_second_origin() -> (
    None
):
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(
        auth,
        issuer="Acme",
        passkeys=make_settings(origins=[ORIGIN, SECOND_ORIGIN]),
    )
    authenticator = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        user = await create_member(auth, "bob@example.com")

        # Register using the SECOND configured origin
        reg_begin = await mfa.passkey_registration_begin(
            user, password=PASSWORD
        )
        reg_response = authenticator.register(
            reg_begin.options,
            origin=SECOND_ORIGIN,
            sign_count=0,
            backup_eligible=True,
            backup_state=True,
        )
        await mfa.passkey_registration_complete(
            user,
            handle=reg_begin.handle,
            response=reg_response,
            name="Synced Passkey",
        )

        # Passwordless login: user=None, using SECOND configured origin
        clock.advance(15)
        auth_begin = await mfa.passkey_authentication_begin()
        assert auth_begin.options["rpId"] == RP_ID
        assert auth_begin.options["userVerification"] == "required"
        assert not auth_begin.options.get("allowCredentials")

        # WebAuthn spec allows sign_count == 0 when both stored and reported are 0
        auth_response = authenticator.authenticate(
            auth_begin.options,
            origin=SECOND_ORIGIN,
            sign_count=0,
            backup_eligible=True,
            backup_state=True,
        )
        result = await mfa.passkey_authentication_complete(
            handle=auth_begin.handle,
            response=auth_response,
        )
        assert result.user.id == user.id
        assert result.credential.sign_count == 0
        assert result.credential.last_used_at == START + timedelta(seconds=15)
        assert result.user_verified is True
        assert "swk" in result.amr
        assert "user" in result.amr
        assert "mfa" in result.amr

        # Complete passwordless login through Auth.login and verify with auth.identify
        proof = mfa.proof_from_provider(result.user, result.amr, policy="web")
        assert proof is not None
        issued = await auth.login(
            result.user, policy="web", second_factor=proof
        )
        assert isinstance(issued, Issued)
        identified = await auth.identify(
            RequestInfo(cookies={auth.cookie_name: issued.token})
        )
        assert identified.principal is not None
        assert identified.principal.user.id == user.id


# -- Registration security rejections ----------------------------------------


async def test_registration_refuses_origin_rp_challenge_uv_up_and_duplicate_credential() -> (
    None
):
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(auth, issuer="Acme", passkeys=make_settings())
    authenticator = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        alice = await create_member(auth, "sec-reg@example.com")
        bob = await create_member(auth, "sec-reg-bob@example.com")

        # Wrong origin
        b1 = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        r1 = authenticator.register(b1.options, origin="https://evil.example")
        with pytest.raises(PasskeyError, match="origin") as caught_origin:
            await mfa.passkey_registration_complete(
                alice, handle=b1.handle, response=r1
            )
        assert "origin" in (caught_origin.value.beanie_hint or "").lower()

        # Wrong rp_id
        b2 = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        r2 = authenticator.register(b2.options, rp_id="evil.example")
        with pytest.raises(
            PasskeyError, match=r"rp_id|RP ID|relying party"
        ) as caught_rp:
            await mfa.passkey_registration_complete(
                alice, handle=b2.handle, response=r2
            )
        assert "rp_id" in (caught_rp.value.beanie_hint or "").lower()

        # Tampered challenge in clientDataJSON
        b_ch = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        r_ch = authenticator.register(
            b_ch.options, challenge=_b64url(b"tampered-challenge-bytes-123456")
        )
        with pytest.raises(PasskeyError, match="challenge") as caught_ch:
            await mfa.passkey_registration_complete(
                alice, handle=b_ch.handle, response=r_ch
            )
        assert "challenge" in (caught_ch.value.beanie_hint or "").lower()

        # Missing user_verification flag (UV=0)
        b3 = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        r3 = authenticator.register(b3.options, user_verified=False)
        with pytest.raises(
            PasskeyError, match=r"user verification|UV"
        ) as caught_uv:
            await mfa.passkey_registration_complete(
                alice, handle=b3.handle, response=r3
            )
        assert (
            "user verification" in (caught_uv.value.beanie_hint or "").lower()
        )

        # Missing user_presence flag (UP=0)
        b_up = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        r_up = authenticator.register(
            b_up.options, user_present=False, user_verified=True
        )
        with pytest.raises(
            PasskeyError, match=r"user presence|UP"
        ) as caught_up:
            await mfa.passkey_registration_complete(
                alice, handle=b_up.handle, response=r_up
            )
        assert "user presence" in (caught_up.value.beanie_hint or "").lower()

        # Register once validly
        b_ok = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        await mfa.passkey_registration_complete(
            alice,
            handle=b_ok.handle,
            response=authenticator.register(b_ok.options),
            name="Alice Key",
        )

        # Re-registering the same credential_id for the same user is refused
        b_dup_same = await mfa.passkey_registration_begin(
            alice, password=PASSWORD
        )
        with pytest.raises(
            PasskeyError, match=r"already registered|duplicate"
        ) as caught_dup_same:
            await mfa.passkey_registration_complete(
                alice,
                handle=b_dup_same.handle,
                response=authenticator.register(b_dup_same.options),
            )
        assert (
            "already" in (caught_dup_same.value.beanie_hint or "").lower()
            or "credential"
            in (caught_dup_same.value.beanie_hint or "").lower()
        )

        # Re-registering the same credential_id for another user (hijack) is refused
        b_dup_other = await mfa.passkey_registration_begin(
            bob, password=PASSWORD
        )
        with pytest.raises(
            PasskeyError, match=r"already registered|duplicate"
        ) as caught_dup_other:
            await mfa.passkey_registration_complete(
                bob,
                handle=b_dup_other.handle,
                response=authenticator.register(b_dup_other.options),
            )
        assert (
            "already" in (caught_dup_other.value.beanie_hint or "").lower()
            or "credential"
            in (caught_dup_other.value.beanie_hint or "").lower()
        )
        assert len(await mfa.passkey_list(alice)) == 1
        assert await mfa.passkey_list(bob) == []


async def test_registration_refuses_unknown_replayed_expired_wrong_purpose_and_wrong_user_challenge() -> (
    None
):
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(
        auth,
        issuer="Acme",
        passkeys=make_settings(challenge_ttl=timedelta(seconds=60)),
    )
    auth1 = SoftwareAuthenticator()
    auth2 = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        alice = await create_member(auth, "alice-replay@example.com")
        bob = await create_member(auth, "bob-replay@example.com")

        # Unknown / nonexistent handle
        b_ref = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        with pytest.raises(
            PasskeyError, match=r"not found|unknown"
        ) as caught_unk:
            await mfa.passkey_registration_complete(
                alice,
                handle="nonexistent-handle-value",
                response=auth1.register(b_ref.options),
            )
        assert "begin" in (caught_unk.value.beanie_hint or "").lower()

        # Authentication handle passed to registration_complete (kind confusion)
        auth_chal = await mfa.passkey_authentication_begin()
        with pytest.raises(
            PasskeyError, match=r"purpose|registration|authentication"
        ) as caught_kind:
            await mfa.passkey_registration_complete(
                alice,
                handle=auth_chal.handle,
                response=auth1.register(b_ref.options),
            )
        assert (
            "passkey_registration_begin"
            in (caught_kind.value.beanie_hint or "").lower()
        )

        # Sequential replayed challenge handle
        b1 = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        await mfa.passkey_registration_complete(
            alice, handle=b1.handle, response=auth1.register(b1.options)
        )
        with pytest.raises(
            PasskeyError, match=r"already used|replayed"
        ) as caught_replay:
            await mfa.passkey_registration_complete(
                alice, handle=b1.handle, response=auth2.register(b1.options)
            )
        assert "begin" in (caught_replay.value.beanie_hint or "").lower()

        # Concurrent replay of the same registration handle: exactly one wins
        b_conc = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        k_c1 = SoftwareAuthenticator()
        k_c2 = SoftwareAuthenticator()
        outcomes = await asyncio.gather(
            mfa.passkey_registration_complete(
                alice,
                handle=b_conc.handle,
                response=k_c1.register(b_conc.options),
            ),
            mfa.passkey_registration_complete(
                alice,
                handle=b_conc.handle,
                response=k_c2.register(b_conc.options),
            ),
            return_exceptions=True,
        )
        wins = [o for o in outcomes if isinstance(o, PasskeyCredential)]
        losses = [o for o in outcomes if isinstance(o, PasskeyError)]
        assert len(wins) == 1
        assert len(losses) == 1
        assert (
            "used" in str(losses[0]).lower()
            or "replay" in str(losses[0]).lower()
        )
        assert "begin" in (losses[0].beanie_hint or "").lower()

        # Expired challenge
        b_exp = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        clock.advance(61)
        with pytest.raises(PasskeyError, match="expired") as caught_exp:
            await mfa.passkey_registration_complete(
                alice,
                handle=b_exp.handle,
                response=auth2.register(b_exp.options),
            )
        assert "begin" in (caught_exp.value.beanie_hint or "").lower()

        # Wrong user attempting to complete Alice's challenge
        b_other = await mfa.passkey_registration_begin(
            alice, password=PASSWORD
        )
        with pytest.raises(
            PasskeyError, match=r"user|belong|mismatch"
        ) as caught_user:
            await mfa.passkey_registration_complete(
                bob,
                handle=b_other.handle,
                response=auth2.register(b_other.options),
            )
        assert "user" in (caught_user.value.beanie_hint or "").lower()


# -- Authentication security rejections --------------------------------------


async def test_authentication_refuses_origin_rp_challenge_uv_up_signature_replay_expiry_clone_and_disabled_user() -> (
    None
):
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(
        auth,
        issuer="Acme",
        passkeys=make_settings(challenge_ttl=timedelta(seconds=60)),
    )
    authenticator = SoftwareAuthenticator()
    unknown_auth = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        alice = await create_member(auth, "alice-auth@example.com")
        bob = await create_member(auth, "bob-auth@example.com")

        # User with no passkeys cannot start 2FA passkey auth
        with pytest.raises(MFAStateError, match="passkey") as caught_none:
            await mfa.passkey_authentication_begin(alice)
        assert (
            "passkey_registration_begin"
            in (caught_none.value.beanie_hint or "").lower()
        )

        # Register Alice's authenticator at sign_count=5
        reg_b = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        await mfa.passkey_registration_complete(
            alice,
            handle=reg_b.handle,
            response=authenticator.register(reg_b.options, sign_count=5),
            name="Primary Key",
        )

        # Unknown handle
        a_ref = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(
            PasskeyError, match=r"not found|unknown"
        ) as caught_unk_handle:
            await mfa.passkey_authentication_complete(
                handle="nonexistent-auth-handle",
                response=authenticator.authenticate(
                    a_ref.options, sign_count=6
                ),
                user=alice,
            )
        assert "begin" in (caught_unk_handle.value.beanie_hint or "").lower()

        # Registration handle passed to authentication_complete (kind confusion)
        reg_kind = await mfa.passkey_registration_begin(
            alice, password=PASSWORD
        )
        with pytest.raises(
            PasskeyError, match=r"purpose|registration|authentication"
        ) as caught_kind:
            await mfa.passkey_authentication_complete(
                handle=reg_kind.handle,
                response=authenticator.authenticate(
                    a_ref.options, sign_count=6
                ),
                user=alice,
            )
        assert (
            "passkey_authentication_begin"
            in (caught_kind.value.beanie_hint or "").lower()
        )

        # Wrong origin
        a1 = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(PasskeyError, match="origin") as caught_origin:
            await mfa.passkey_authentication_complete(
                handle=a1.handle,
                response=authenticator.authenticate(
                    a1.options, origin="https://evil.example", sign_count=6
                ),
                user=alice,
            )
        assert "origin" in (caught_origin.value.beanie_hint or "").lower()

        # Wrong rp_id
        a2 = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(
            PasskeyError, match=r"rp_id|RP ID|relying party"
        ) as caught_rp:
            await mfa.passkey_authentication_complete(
                handle=a2.handle,
                response=authenticator.authenticate(
                    a2.options, rp_id="evil.example", sign_count=6
                ),
                user=alice,
            )
        assert "rp_id" in (caught_rp.value.beanie_hint or "").lower()

        # Tampered challenge in clientDataJSON
        a_ch = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(PasskeyError, match="challenge") as caught_ch:
            await mfa.passkey_authentication_complete(
                handle=a_ch.handle,
                response=authenticator.authenticate(
                    a_ch.options,
                    challenge=_b64url(b"wrong-auth-challenge-bytes-1234"),
                    sign_count=6,
                ),
                user=alice,
            )
        assert "challenge" in (caught_ch.value.beanie_hint or "").lower()

        # Missing user_verification flag (UV=0)
        a3 = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(
            PasskeyError, match=r"user verification|UV"
        ) as caught_uv:
            await mfa.passkey_authentication_complete(
                handle=a3.handle,
                response=authenticator.authenticate(
                    a3.options, user_verified=False, sign_count=6
                ),
                user=alice,
            )
        assert (
            "user verification" in (caught_uv.value.beanie_hint or "").lower()
        )

        # Missing user_presence flag (UP=0)
        a_up = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(
            PasskeyError, match=r"user presence|UP"
        ) as caught_up:
            await mfa.passkey_authentication_complete(
                handle=a_up.handle,
                response=authenticator.authenticate(
                    a_up.options,
                    user_present=False,
                    user_verified=True,
                    sign_count=6,
                ),
                user=alice,
            )
        assert "user presence" in (caught_up.value.beanie_hint or "").lower()

        # Tampered signature
        a4 = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(PasskeyError, match="signature") as caught_sig:
            await mfa.passkey_authentication_complete(
                handle=a4.handle,
                response=authenticator.authenticate(
                    a4.options, tamper_signature=True, sign_count=6
                ),
                user=alice,
            )
        assert "signature" in (caught_sig.value.beanie_hint or "").lower()

        # Cloned / non-increasing sign_count (stored=5, reported=5 and 4)
        for bad_count in (5, 4):
            a_clone = await mfa.passkey_authentication_begin(alice)
            with pytest.raises(
                PasskeyError, match=r"sign.?count|cloned|replayed"
            ) as caught_clone:
                await mfa.passkey_authentication_complete(
                    handle=a_clone.handle,
                    response=authenticator.authenticate(
                        a_clone.options, sign_count=bad_count
                    ),
                    user=alice,
                )
            hint_lower = (caught_clone.value.beanie_hint or "").lower()
            assert "cloned" in hint_lower or "remove" in hint_lower

        # Unknown credential
        a_unk = await mfa.passkey_authentication_begin()
        with pytest.raises(PasskeyError, match="credential") as caught_unk:
            await mfa.passkey_authentication_complete(
                handle=a_unk.handle,
                response=unknown_auth.authenticate(
                    a_unk.options, sign_count=1
                ),
            )
        assert "register" in (caught_unk.value.beanie_hint or "").lower()

        # Sequential replayed challenge handle
        a_ok = await mfa.passkey_authentication_begin(alice)
        ok_resp = authenticator.authenticate(a_ok.options, sign_count=6)
        await mfa.passkey_authentication_complete(
            handle=a_ok.handle, response=ok_resp, user=alice
        )
        with pytest.raises(
            PasskeyError, match=r"already used|replayed"
        ) as caught_replay:
            await mfa.passkey_authentication_complete(
                handle=a_ok.handle,
                response=authenticator.authenticate(
                    a_ok.options, sign_count=7
                ),
                user=alice,
            )
        assert "begin" in (caught_replay.value.beanie_hint or "").lower()

        # Concurrent replay of the same authentication handle: exactly one wins
        a_conc = await mfa.passkey_authentication_begin(alice)
        conc_resp = authenticator.authenticate(a_conc.options, sign_count=7)
        auth_outcomes = await asyncio.gather(
            mfa.passkey_authentication_complete(
                handle=a_conc.handle, response=conc_resp, user=alice
            ),
            mfa.passkey_authentication_complete(
                handle=a_conc.handle, response=conc_resp, user=alice
            ),
            return_exceptions=True,
        )
        auth_wins = [
            o for o in auth_outcomes if isinstance(o, PasskeyAuthentication)
        ]
        auth_losses = [o for o in auth_outcomes if isinstance(o, PasskeyError)]
        assert len(auth_wins) == 1
        assert len(auth_losses) == 1
        assert (
            "used" in str(auth_losses[0]).lower()
            or "replay" in str(auth_losses[0]).lower()
        )
        assert "begin" in (auth_losses[0].beanie_hint or "").lower()

        # Expired challenge
        a_exp = await mfa.passkey_authentication_begin(alice)
        clock.advance(61)
        with pytest.raises(PasskeyError, match="expired") as caught_exp:
            await mfa.passkey_authentication_complete(
                handle=a_exp.handle,
                response=authenticator.authenticate(
                    a_exp.options, sign_count=8
                ),
                user=alice,
            )
        assert "begin" in (caught_exp.value.beanie_hint or "").lower()

        # Challenge binding mismatch: Alice's user-bound challenge completed with user=Bob
        alice_chal = await mfa.passkey_authentication_begin(alice)
        with pytest.raises(
            PasskeyError, match=r"user|belong|mismatch"
        ) as caught_bind:
            await mfa.passkey_authentication_complete(
                handle=alice_chal.handle,
                response=authenticator.authenticate(
                    alice_chal.options, sign_count=8
                ),
                user=bob,
            )
        assert "user" in (caught_bind.value.beanie_hint or "").lower()

        # Discoverable (user=None) challenge completed with user=Bob for Alice's credential
        disc_chal = await mfa.passkey_authentication_begin()
        with pytest.raises(
            PasskeyError, match=r"user|belong|mismatch"
        ) as caught_disc_mismatch:
            await mfa.passkey_authentication_complete(
                handle=disc_chal.handle,
                response=authenticator.authenticate(
                    disc_chal.options, sign_count=8
                ),
                user=bob,
            )
        assert "user" in (caught_disc_mismatch.value.beanie_hint or "").lower()

        # Alice's credential presented for Bob's challenge
        bob_auth = SoftwareAuthenticator()
        bob_reg = await mfa.passkey_registration_begin(bob, password=PASSWORD)
        await mfa.passkey_registration_complete(
            bob,
            handle=bob_reg.handle,
            response=bob_auth.register(bob_reg.options),
        )
        bob_chal = await mfa.passkey_authentication_begin(bob)
        with pytest.raises(
            PasskeyError, match=r"user|belong|mismatch"
        ) as caught_cross:
            await mfa.passkey_authentication_complete(
                handle=bob_chal.handle,
                response=authenticator.authenticate(
                    bob_chal.options, sign_count=8
                ),
                user=bob,
            )
        assert "user" in (caught_cross.value.beanie_hint or "").lower()

        # Disabled user (is_active=False) is refused during passkey authentication
        await alice.set({Member.is_active: False})
        a_dis = await mfa.passkey_authentication_begin()
        with pytest.raises(
            PasskeyError, match=r"inactive|disabled"
        ) as caught_disabled:
            await mfa.passkey_authentication_complete(
                handle=a_dis.handle,
                response=authenticator.authenticate(
                    a_dis.options, sign_count=9
                ),
            )
        assert (
            "active" in (caught_disabled.value.beanie_hint or "").lower()
            or "enable" in (caught_disabled.value.beanie_hint or "").lower()
        )
        assert isinstance(await auth.login(alice, policy="web"), LoginRefused)


# -- List and remove ---------------------------------------------------------


async def test_passkey_list_and_remove_revokes_credential() -> None:
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(auth, issuer="Acme", passkeys=make_settings())
    key_a = SoftwareAuthenticator()
    key_b = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        alice = await create_member(auth, "alice-list@example.com")
        bob = await create_member(auth, "bob-list@example.com")

        for key, label in ((key_a, "Laptop"), (key_b, "Phone")):
            b = await mfa.passkey_registration_begin(alice, password=PASSWORD)
            await mfa.passkey_registration_complete(
                alice,
                handle=b.handle,
                response=key.register(b.options),
                name=label,
            )
            clock.advance(5)

        listed = await mfa.passkey_list(alice)
        assert [c.name for c in listed] == ["Laptop", "Phone"]
        assert await mfa.passkey_list(bob) == []

        # Bob cannot remove Alice's passkey
        assert (
            await mfa.passkey_remove(
                bob, key_a.credential_id_b64, password=PASSWORD
            )
            is False
        )
        assert len(await mfa.passkey_list(alice)) == 2

        # Alice removes key_a
        assert (
            await mfa.passkey_remove(
                alice, key_a.credential_id_b64, password=PASSWORD
            )
            is True
        )
        assert (
            await mfa.passkey_remove(
                alice, key_a.credential_id_b64, password=PASSWORD
            )
            is False
        )
        remaining = await mfa.passkey_list(alice)
        assert [c.credential_id for c in remaining] == [
            key_b.credential_id_b64
        ]

        # Removed key_a can no longer authenticate
        a_begin = await mfa.passkey_authentication_begin()
        with pytest.raises(PasskeyError, match="credential") as caught:
            await mfa.passkey_authentication_complete(
                handle=a_begin.handle,
                response=key_a.authenticate(a_begin.options, sign_count=1),
            )
        assert "register" in (caught.value.beanie_hint or "").lower()


def _totp_code(secret: str, clock: Clock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


async def test_totp_and_passkey_co_enrollment_disable_totp_preserves_passkey_login() -> (
    None
):
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(auth, issuer="Acme", passkeys=make_settings())
    authenticator = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        user = await create_member(auth, "coenrolled@example.com")

        # Enroll TOTP first
        enrollment = await mfa.begin_totp(
            user, password="a long enough password"
        )
        await mfa.confirm_totp(user, _totp_code(enrollment.secret, clock))
        assert await mfa.is_enrolled(user) is True

        # Enroll a passkey alongside TOTP
        reg_begin = await mfa.passkey_registration_begin(
            user, password=PASSWORD
        )
        await mfa.passkey_registration_complete(
            user,
            handle=reg_begin.handle,
            response=authenticator.register(reg_begin.options, sign_count=1),
            name="Backup Key",
        )

        # Proof tracking when both TOTP and passkey are enrolled
        clock.advance(30)
        auth_b1 = await mfa.passkey_authentication_begin(user)
        res1 = await mfa.passkey_authentication_complete(
            handle=auth_b1.handle,
            response=authenticator.authenticate(auth_b1.options, sign_count=2),
            user=user,
        )
        proof1 = mfa.proof_from_provider(res1.user, res1.amr, policy="web")
        assert proof1 is not None
        issued1 = await auth.login(user, policy="web", second_factor=proof1)
        assert isinstance(issued1, Issued)

        # Disable TOTP: passkey factor must remain intact so user is NOT locked out
        clock.advance(30)
        await mfa.disable(user, _totp_code(enrollment.secret, clock))
        assert await auth.mfa_realm.enrolled(user) is True
        assert await mfa.is_enrolled(user) is True

        # Passkey authentication + Auth.login still succeeds after TOTP is disabled
        clock.advance(30)
        auth_b2 = await mfa.passkey_authentication_begin(user)
        res2 = await mfa.passkey_authentication_complete(
            handle=auth_b2.handle,
            response=authenticator.authenticate(auth_b2.options, sign_count=3),
            user=user,
        )
        proof2 = mfa.proof_from_provider(res2.user, res2.amr, policy="web")
        assert proof2 is not None
        issued2 = await auth.login(user, policy="web", second_factor=proof2)
        assert isinstance(issued2, Issued)


# -- Lazy import and missing optional dependency -----------------------------


async def test_passkey_json_strings_explicit_transports_optional_uv_malformed_and_concurrent_sign_count() -> (
    None
):
    clock = Clock()
    auth = make_auth(clock)
    mfa = MFA(
        auth,
        issuer="Acme",
        passkeys=make_settings(require_user_verification=False),
    )
    key_json = SoftwareAuthenticator()
    key_no_uv = SoftwareAuthenticator()

    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ):
        alice = await create_member(auth, "edge-cases@example.com")

        # JSON string response with no transports field -> transports == []
        b_json = await mfa.passkey_registration_begin(alice, password=PASSWORD)
        raw_reg = key_json.register(b_json.options, sign_count=1)
        del raw_reg["response"]["transports"]
        cred_json = await mfa.passkey_registration_complete(
            alice,
            handle=b_json.handle,
            response=json.dumps(raw_reg),
            name="JSON Key",
        )
        assert cred_json.transports == []

        # Explicit transports override + JSON string auth response
        b_no_uv = await mfa.passkey_registration_begin(
            alice, password=PASSWORD
        )
        cred_no_uv = await mfa.passkey_registration_complete(
            alice,
            handle=b_no_uv.handle,
            response=key_no_uv.register(
                b_no_uv.options, user_verified=False, sign_count=2
            ),
            name="No UV Key",
            transports=["hybrid"],
        )
        assert cred_no_uv.transports == ["hybrid"]

        a_no_uv = await mfa.passkey_authentication_begin(alice)
        res_no_uv = await mfa.passkey_authentication_complete(
            handle=a_no_uv.handle,
            response=json.dumps(
                key_no_uv.authenticate(
                    a_no_uv.options, user_verified=False, sign_count=3
                )
            ),
            user=alice,
        )
        assert res_no_uv.user_verified is False
        assert res_no_uv.amr == ("hwk",)

        # Malformed JSON / non-object / missing credential id / malformed attestation
        a_bad_json = await mfa.passkey_authentication_begin()
        with pytest.raises(PasskeyError, match="JSON") as c_json:
            await mfa.passkey_authentication_complete(
                handle=a_bad_json.handle, response="{not-json"
            )
        assert "json" in (c_json.value.beanie_hint or "").lower()

        a_bad_type = await mfa.passkey_authentication_begin()
        with pytest.raises(PasskeyError, match=r"mapping|object") as c_type:
            await mfa.passkey_authentication_complete(
                handle=a_bad_type.handle, response="[]"
            )
        assert "dict" in (c_type.value.beanie_hint or "").lower()

        a_no_id = await mfa.passkey_authentication_begin()
        with pytest.raises(PasskeyError, match="credential id") as c_noid:
            await mfa.passkey_authentication_complete(
                handle=a_no_id.handle, response={}
            )
        assert "assertion" in (c_noid.value.beanie_hint or "").lower()

        b_malformed = await mfa.passkey_registration_begin(
            alice, password=PASSWORD
        )
        bad_reg = key_json.register(b_malformed.options)
        bad_reg["response"]["attestationObject"] = _b64url(b"not-cbor-data")
        with pytest.raises(
            PasskeyError, match="verification failed"
        ) as c_malformed:
            await mfa.passkey_registration_complete(
                alice, handle=b_malformed.handle, response=bad_reg
            )
        assert "begin" in (c_malformed.value.beanie_hint or "").lower()

        # Concurrent auth with distinct handles and same sign_count=4: atomic sign_count guard lets only 1 win
        handles = [
            await mfa.passkey_authentication_begin(alice) for _ in range(4)
        ]
        responses = [
            key_no_uv.authenticate(
                h.options, user_verified=False, sign_count=4
            )
            for h in handles
        ]
        race_results = await asyncio.gather(
            *(
                mfa.passkey_authentication_complete(
                    handle=h.handle, response=r, user=alice
                )
                for h, r in zip(handles, responses, strict=True)
            ),
            return_exceptions=True,
        )
        race_wins = [
            o for o in race_results if isinstance(o, PasskeyAuthentication)
        ]
        race_losses = [o for o in race_results if isinstance(o, PasskeyError)]
        assert len(race_wins) == 1
        assert len(race_losses) == 3
        assert all("sign_count" in str(err).lower() for err in race_losses)
        assert all(
            "remove" in (err.beanie_hint or "").lower() for err in race_losses
        )

        # Deleted owner account is refused during passwordless auth
        await alice.delete()
        a_orphan = await mfa.passkey_authentication_begin()
        with pytest.raises(
            PasskeyError, match="owner account"
        ) as caught_orphan:
            await mfa.passkey_authentication_complete(
                handle=a_orphan.handle,
                response=key_json.authenticate(a_orphan.options, sign_count=5),
            )
        assert "account" in (caught_orphan.value.beanie_hint or "").lower()


def test_importing_beanie_auth_does_not_import_webauthn() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, beanie, beanie.auth; assert 'webauthn' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_missing_webauthn_raises_missing_dependency_error_with_hint() -> None:
    script = (
        "BLOCKED = {'webauthn'}\n" + IMPORT_BLOCKER + "import asyncio\n"
        "from beanie.auth import MFA, Auth, Identifiers, MFARealm, PasskeySettings, Secrets, User\n"
        "from beanie.exceptions import MissingDependencyError\n"
        "class U(User):\n"
        "    pass\n"
        "auth = Auth(user_model=U, identifiers=[Identifiers.email()], secrets=Secrets(current='x' * 40), mfa=MFARealm.required())\n"
        "mfa = MFA(auth, issuer='Acme', passkeys=PasskeySettings(rp_id='example.com', origins=['https://example.com']))\n"
        "try:\n"
        "    asyncio.run(mfa.passkey_authentication_begin())\n"
        "except MissingDependencyError as exc:\n"
        "    assert \"pip install 'beanie[auth-passkeys]'\" in (exc.beanie_hint or ''), exc.beanie_hint\n"
        "else:\n"
        "    raise AssertionError('Expected MissingDependencyError')\n"
    )
    proc = run_python(script, cwd=REPOSITORY, isolated=False, timeout=60)
    assert proc.returncode == 0, proc.stderr


async def test_mfa_without_passkeys_still_enforces_second_factor_for_passkey_only_user() -> (
    None
):
    """A passkey-only user must not bypass MFA on an Auth whose MFA(...) was
    constructed without passkeys=, even in a process where PasskeyCredential
    was never passed to init_beanie."""
    clock = Clock()
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        Factor,
        RecoveryCode,
        PasskeyCredential,
        PasskeyChallenge,
    ) as env:
        auth_with_passkeys = make_auth(clock)
        mfa_with_passkeys = MFA(
            auth_with_passkeys,
            issuer="Acme",
            passkeys=make_settings(),
        )
        ann = await create_member(auth_with_passkeys, "ann@example.com")
        bob = await create_member(auth_with_passkeys, "bob@example.com")

        # Enroll ann with ONLY a passkey (no TOTP factor)
        authenticator = SoftwareAuthenticator()
        begin = await mfa_with_passkeys.passkey_registration_begin(
            ann, password=PASSWORD
        )
        cred = await mfa_with_passkeys.passkey_registration_complete(
            ann,
            handle=begin.handle,
            response=authenticator.register(begin.options),
            name="Security Key",
        )

        # Control: Auth with passkeys= enforces MFA for ann
        assert await mfa_with_passkeys.is_enrolled(ann) is True
        with pytest.raises(SecondFactorRequiredError) as control_err:
            await auth_with_passkeys.login(ann, policy="web")
        assert control_err.value.pending
        assert "second factor" in control_err.value.message.lower()

        # Second Auth on the same DB/realm with MFA(...) WITHOUT passkeys=
        auth_without_passkeys = make_auth(clock)
        mfa_without_passkeys = MFA(
            auth_without_passkeys,
            issuer="Acme",
        )

        assert await mfa_without_passkeys.is_enrolled(ann) is True
        assert await mfa_without_passkeys.required(ann) is True
        with pytest.raises(SecondFactorRequiredError) as gate_err:
            await auth_without_passkeys.login(ann, policy="web")
        assert gate_err.value.pending
        assert "second factor" in gate_err.value.message.lower()

        # HTTP Basic on the Auth without passkeys= also refuses ann
        basic_ann = await BasicStrategy().identify(
            auth_without_passkeys,
            Credential(
                transport="basic",
                username="ann@example.com",
                value=PASSWORD,
            ),
            RequestInfo(),
        )
        assert basic_ann.principal is None
        assert basic_ann.reason is IdentifyReason.SECOND_FACTOR

        # Separate process where PasskeyCredential / PasskeyChallenge are NOT
        # initialized in init_beanie at all (only Factor/RecoveryCode): proves
        # MFA without passkeys= reads Factor rows instead of querying
        # PasskeyCredential directly.
        probe = f"""
import asyncio
from pymongo import AsyncMongoClient
from beanie import init_beanie
from beanie.auth import (
    MFA, Auth, BasicStrategy, Credential, Factor, Identifier, Identifiers,
    IdentifyReason, Issued, MFARealm, RecoveryCode, RequestInfo, Secrets,
    Session, Token, TokenSettings, User,
)
from beanie.exceptions import SecondFactorRequiredError

class Member(User):
    class Settings:
        name = "passkey_members"

class MemberIdentifier(Identifier):
    class Settings:
        name = "passkey_identifiers"
        indexes = Identifier.Settings.indexes

class MemberToken(Token):
    class Settings:
        name = "passkey_tokens"
        indexes = Token.Settings.indexes

async def main() -> None:
    client = AsyncMongoClient({server_dsn()!r})
    try:
        db = client[{env.database.name!r}]
        await init_beanie(
            database=db,
            document_models=[Member, MemberIdentifier, MemberToken, Factor, RecoveryCode],
        )
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            secrets=Secrets(current={SECRET!r}),
            tokens=TokenSettings(policies={{"web": Session()}}),
            mfa=MFARealm.required(),
        )
        mfa = MFA(auth, issuer="Acme")
        ann = await auth.find_user("email", "ann@example.com")
        bob = await auth.find_user("email", "bob@example.com")
        assert ann is not None and bob is not None
        assert await mfa.is_enrolled(ann) is True
        assert await mfa.required(ann) is True
        try:
            await auth.login(ann, policy="web")
        except SecondFactorRequiredError as exc:
            assert exc.pending
            assert "second factor" in exc.message.lower()
        else:
            raise AssertionError("Expected SecondFactorRequiredError for ann")
        basic = await BasicStrategy().identify(
            auth,
            Credential(transport="basic", username="ann@example.com", value={PASSWORD!r}),
            RequestInfo(),
        )
        assert basic.principal is None
        assert basic.reason is IdentifyReason.SECOND_FACTOR
        assert await mfa.is_enrolled(bob) is False
        assert isinstance(await auth.login(bob, policy="web"), Issued)
    finally:
        await client.close()

asyncio.run(main())
"""
        proc = run_python(probe, cwd=REPOSITORY, isolated=False, timeout=60)
        assert proc.returncode == 0, proc.stderr

        # Control: unenrolled user bob still logs in normally
        assert await mfa_without_passkeys.is_enrolled(bob) is False
        bob_issued = await auth_without_passkeys.login(bob, policy="web")
        assert isinstance(bob_issued, Issued)

        # Control: once ann removes her passkey, MFA is no longer required
        await mfa_with_passkeys.passkey_remove(
            ann, cred.credential_id, password=PASSWORD
        )
        assert await mfa_without_passkeys.is_enrolled(ann) is False
        ann_issued = await auth_without_passkeys.login(ann, policy="web")
        assert isinstance(ann_issued, Issued)

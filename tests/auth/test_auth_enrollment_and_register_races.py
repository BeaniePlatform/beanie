"""Concurrency and cancellation races in passkey MFA, TOTP enrollment, and user registration."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import struct
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from pymongo import AsyncMongoClient, monitoring

from beanie.actions import Insert, before_event
from beanie.auth import (
    ADMINISTRATOR,
    MFA,
    Auth,
    Factor,
    Identifier,
    Identifiers,
    Issued,
    LinkPolicy,
    LoginThrottle,
    MFARealm,
    PasskeyChallenge,
    PasskeyCredential,
    PasskeySettings,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RoleSync,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import MFANotConfiguredError, MFAStateError
from tests.support.database import init, server_dsn
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

START = datetime(2090, 3, 1, 10, 0, 7, tzinfo=UTC)
SECRET = "r" * 40
RP_ID = "example.com"
ORIGIN = "https://example.com"
PASSWORD = "a long enough password"

BEFORE_IDENTIFIER_INSERT: list[tuple[str, Callable[[], Awaitable[None]]]] = []


class RaceMember(User):
    class Settings:
        name = "auth_race_members"


class RaceIdentifier(Identifier):
    @before_event(Insert)
    async def wait_before_identifier_insert(self) -> None:
        for index, (kind, hook) in enumerate(BEFORE_IDENTIFIER_INSERT):
            if self.kind == kind:
                BEFORE_IDENTIFIER_INSERT.pop(index)
                await hook()
                return

    class Settings:
        name = "auth_race_identifiers"
        indexes = Identifier.Settings.indexes


class RaceToken(Token):
    class Settings:
        name = "auth_race_tokens"
        indexes = Token.Settings.indexes


class RaceSocial(SocialAccount):
    class Settings:
        name = "auth_race_social"
        indexes = SocialAccount.Settings.indexes


class RaceFactor(Factor):
    class Settings:
        name = "auth_race_factors"
        indexes = Factor.Settings.indexes


class RaceRecoveryCode(RecoveryCode):
    class Settings:
        name = "auth_race_recovery_codes"
        indexes = RecoveryCode.Settings.indexes


class RacePasskeyCredential(PasskeyCredential):
    class Settings:
        name = "auth_race_passkey_credentials"
        indexes = PasskeyCredential.Settings.indexes


class RacePasskeyChallenge(PasskeyChallenge):
    class Settings:
        name = "auth_race_passkey_challenges"
        indexes = PasskeyChallenge.Settings.indexes


@pytest.fixture(autouse=True)
def clear_identifier_hooks():
    BEFORE_IDENTIFIER_INSERT.clear()
    yield
    BEFORE_IDENTIFIER_INSERT.clear()


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class CommandStartedSignal(monitoring.CommandListener):
    """Signals an asyncio.Event when a matching MongoDB command starts on the wire."""

    def __init__(self, commands: set[str], collection: str) -> None:
        self._commands = commands
        self._collection = collection
        self.event = asyncio.Event()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.command_name in self._commands
            and event.command.get(event.command_name) == self._collection
        ):
            self.event.set()

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


class StaticProvider:
    name = "corp"

    def __init__(self, identity: ProviderIdentity) -> None:
        self.identity = identity

    async def identify(self, proof: Any) -> ProviderIdentity:
        return self.identity


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _code_now(secret: str, clock: Clock, shift: int = 0) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30 + shift
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


class SoftwareAuthenticator:
    """Real ECDSA P-256 WebAuthn authenticator for passkey ceremonies."""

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

    def register(self, options: dict[str, Any]) -> dict[str, Any]:
        rp_id_hash = hashlib.sha256(
            options["rp"]["id"].encode("utf-8")
        ).digest()
        flags = 0x40 | 0x01 | 0x04  # AT | UP | UV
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
        flags = 0x01 | 0x04  # UP | UV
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


def _passkey_settings() -> PasskeySettings:
    return PasskeySettings(
        rp_id=RP_ID,
        origins=(ORIGIN,),
        credential_model=RacePasskeyCredential,
        challenge_model=RacePasskeyChallenge,
    )


def _make_auth(
    clock: Clock,
    *,
    database: Any = None,
    mfa: MFARealm | None = None,
    identifiers: list[Any] | None = None,
    authenticators: list[Any] | None = None,
    link_policy: LinkPolicy | None = None,
) -> Auth[RaceMember]:
    return Auth(
        user_model=RaceMember,
        identifier_model=RaceIdentifier,
        token_model=RaceToken,
        identifiers=identifiers
        if identifiers is not None
        else [Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        throttle=LoginThrottle(slow_delay=0, per_address=10_000),
        mfa=mfa if mfa is not None else MFARealm.required(RaceFactor),
        social=SocialSettings(
            social_model=RaceSocial,
            authenticators=authenticators or [],
            link_policy=link_policy
            if link_policy is not None
            else LinkPolicy(),
        ),
        clock=clock,
        database=database,
    )


def _make_mfa(
    auth: Auth[RaceMember], *, passkeys: bool = False
) -> MFA[RaceMember]:
    return MFA(
        auth,
        issuer="Acme Corp",
        recovery_model=RaceRecoveryCode,
        passkeys=_passkey_settings() if passkeys else None,
    )


# -- Passkey two-write races -------------------------------------------------


async def test_passkey_remove_and_register_race_keeps_mfa_enforced_and_proof_usable() -> (
    None
):
    async with init(
        RaceMember,
        RaceIdentifier,
        RaceToken,
        RaceSocial,
        RaceFactor,
        RaceRecoveryCode,
        RacePasskeyCredential,
        RacePasskeyChallenge,
    ) as env:
        clock = Clock()
        factor_delete = CommandStartedSignal({"delete"}, "auth_race_factors")
        pod_a_client: AsyncMongoClient[Any] = AsyncMongoClient(
            server_dsn(),
            appName=unique_app_name(),
            event_listeners=[factor_delete],
        )
        try:
            pod_a_db = pod_a_client[env.database.name]
            web_a = _make_auth(clock, database=pod_a_db)
            mfa_a = _make_mfa(web_a, passkeys=True)
            web_b = _make_auth(clock, database=env.database)
            mfa_b = _make_mfa(web_b, passkeys=True)
            worker = _make_auth(clock, database=env.database)

            ann = await web_b.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            device_a = SoftwareAuthenticator()
            reg_a = await mfa_b.passkey_registration_begin(
                ann, password=PASSWORD
            )
            await mfa_b.passkey_registration_complete(
                ann,
                handle=reg_a.handle,
                response=device_a.register(reg_a.options),
                name="Device A",
            )

            # Control: realm-only worker refuses password-only login while passkey is active
            with pytest.raises(MFANotConfiguredError, match="MFA") as caught:
                await worker.login(ann, policy="web")
            assert caught.value.beanie_hint

            device_b = SoftwareAuthenticator()
            reg_b = await mfa_b.passkey_registration_begin(
                ann, password=PASSWORD
            )
            reg_b_response = device_b.register(reg_b.options)

            async with failpoint(
                pod_a_client,
                data={
                    "failCommands": ["delete"],
                    "blockConnection": True,
                    "blockTimeMS": 500,
                },
            ):
                remove_task = asyncio.create_task(
                    mfa_a.passkey_remove(
                        ann, device_a.credential_id_b64, password=PASSWORD
                    )
                )
                # Wait deterministically until Pod A has deleted device_a,
                # checked has_credentials (False), and sent the delete on auth_race_factors.
                await asyncio.wait_for(factor_delete.event.wait(), timeout=5.0)
                await mfa_b.passkey_registration_complete(
                    ann,
                    handle=reg_b.handle,
                    response=reg_b_response,
                    name="Device B",
                )
                removed = await remove_task
                assert removed is True

            creds = await mfa_b.passkey_list(ann)
            assert [c.credential_id for c in creds] == [
                device_b.credential_id_b64
            ]

            # Realm-only worker must still refuse password-only login
            with pytest.raises(MFANotConfiguredError, match="MFA") as caught:
                await worker.login(ann, policy="web")
            assert caught.value.beanie_hint

            # Passkey proof must be accepted by web.login
            auth_opts = await mfa_b.passkey_authentication_begin(ann)
            verified = await mfa_b.passkey_authentication_complete(
                handle=auth_opts.handle,
                response=device_b.authenticate(auth_opts.options),
                user=ann,
            )
            proof = mfa_b.proof_from_provider(ann, verified.amr, "web")
            assert proof is not None
            issued = await web_b.login(ann, policy="web", second_factor=proof)
            assert isinstance(issued, Issued)

            # Non-race control: removing the last remaining passkey lifts the realm-only gate
            assert (
                await mfa_b.passkey_remove(
                    ann, device_b.credential_id_b64, password=PASSWORD
                )
                is True
            )
            assert await mfa_b.passkey_list(ann) == []
            worker_issued = await worker.login(ann, policy="web")
            assert isinstance(worker_issued, Issued)
        finally:
            await pod_a_client.close()


async def test_passkey_missing_marker_heals_on_authentication_and_accepts_proof() -> (
    None
):
    async with init(
        RaceMember,
        RaceIdentifier,
        RaceToken,
        RaceSocial,
        RaceFactor,
        RaceRecoveryCode,
        RacePasskeyCredential,
        RacePasskeyChallenge,
    ) as env:
        clock = Clock()
        web = _make_auth(clock, database=env.database)
        mfa = _make_mfa(web, passkeys=True)
        worker = _make_auth(clock, database=env.database)

        ann = await web.register(
            identifiers={"email": "heal@example.com"}, password=PASSWORD
        )
        device = SoftwareAuthenticator()
        reg = await mfa.passkey_registration_begin(ann, password=PASSWORD)
        await mfa.passkey_registration_complete(
            ann,
            handle=reg.handle,
            response=device.register(reg.options),
            name="Laptop",
        )

        # Simulate a crash between credential insert and marker write
        await RaceFactor.find({"user_id": ann.id, "kind": "passkey"}).delete()

        # Passkey authentication must heal the marker so proof is accepted
        auth_opts = await mfa.passkey_authentication_begin(ann)
        verified = await mfa.passkey_authentication_complete(
            handle=auth_opts.handle,
            response=device.authenticate(auth_opts.options),
            user=ann,
        )
        proof = mfa.proof_from_provider(ann, verified.amr, "web")
        assert proof is not None
        issued = await web.login(ann, policy="web", second_factor=proof)
        assert isinstance(issued, Issued)

        # Realm-only worker now sees the healed marker and refuses password-only login
        with pytest.raises(MFANotConfiguredError, match="MFA") as caught:
            await worker.login(ann, policy="web")
        assert caught.value.beanie_hint


# -- TOTP begin_totp / confirm_totp races ------------------------------------


async def test_totp_begin_cannot_overwrite_confirmed_factor_during_confirm_race() -> (
    None
):
    async with init(
        RaceMember,
        RaceIdentifier,
        RaceToken,
        RaceSocial,
        RaceFactor,
        RaceRecoveryCode,
    ) as env:
        clock = Clock()
        factor_write = CommandStartedSignal(
            {"update", "findAndModify"}, "auth_race_factors"
        )
        pod_b_client: AsyncMongoClient[Any] = AsyncMongoClient(
            server_dsn(),
            appName=unique_app_name(),
            event_listeners=[factor_write],
        )
        try:
            pod_b_db = pod_b_client[env.database.name]
            auth_a = _make_auth(clock, database=env.database)
            mfa_a = _make_mfa(auth_a)
            auth_b = _make_auth(clock, database=pod_b_db)
            mfa_b = _make_mfa(auth_b)

            ann = await auth_a.register(
                identifiers={"email": "totp-confirm@example.com"},
                password=PASSWORD,
            )
            first = await mfa_a.begin_totp(ann, password=PASSWORD)
            first_code = _code_now(first.secret, clock)

            async with failpoint(
                pod_b_client,
                data={
                    "failCommands": ["update", "findAndModify"],
                    "blockConnection": True,
                    "blockTimeMS": 500,
                },
            ):
                begin_task = asyncio.create_task(
                    mfa_b.begin_totp(ann, password=PASSWORD)
                )
                await asyncio.wait_for(factor_write.event.wait(), timeout=5.0)
                codes = await mfa_a.confirm_totp(ann, first_code)
                assert len(codes) == 10

                with pytest.raises(
                    MFAStateError,
                    match="already has an authenticator app",
                ) as caught:
                    await begin_task
                assert caught.value.beanie_hint

            clock.advance(30)
            assert (
                await mfa_a.verify(ann, _code_now(first.secret, clock)) is True
            )
        finally:
            await pod_b_client.close()


async def test_totp_confirm_cannot_confirm_secret_replaced_by_concurrent_begin() -> (
    None
):
    async with init(
        RaceMember,
        RaceIdentifier,
        RaceToken,
        RaceSocial,
        RaceFactor,
        RaceRecoveryCode,
    ) as env:
        clock = Clock()
        factor_write = CommandStartedSignal(
            {"update", "findAndModify"}, "auth_race_factors"
        )
        pod_a_client: AsyncMongoClient[Any] = AsyncMongoClient(
            server_dsn(),
            appName=unique_app_name(),
            event_listeners=[factor_write],
        )
        try:
            pod_a_db = pod_a_client[env.database.name]
            auth_a = _make_auth(clock, database=pod_a_db)
            mfa_a = _make_mfa(auth_a)
            auth_b = _make_auth(clock, database=env.database)
            mfa_b = _make_mfa(auth_b)

            ann = await auth_b.register(
                identifiers={"email": "totp-replace@example.com"},
                password=PASSWORD,
            )
            first = await mfa_b.begin_totp(ann, password=PASSWORD)
            first_code = _code_now(first.secret, clock)

            async with failpoint(
                pod_a_client,
                data={
                    "failCommands": ["update", "findAndModify"],
                    "blockConnection": True,
                    "blockTimeMS": 500,
                },
            ):

                async def _run_confirm() -> list[str]:
                    return await mfa_a.confirm_totp(ann, first_code)

                confirm_task: asyncio.Task[list[str]] = asyncio.create_task(
                    _run_confirm()
                )
                await asyncio.wait_for(factor_write.event.wait(), timeout=5.0)
                second = await mfa_b.begin_totp(ann, password=PASSWORD)
                assert second.secret != first.secret

                with pytest.raises(
                    MFAStateError, match="no enrollment"
                ) as caught:
                    await confirm_task
                assert caught.value.beanie_hint

            assert await mfa_b.is_enrolled(ann) is False
            codes = await mfa_b.confirm_totp(
                ann, _code_now(second.secret, clock)
            )
            assert len(codes) == 10
            clock.advance(30)
            assert (
                await mfa_b.verify(ann, _code_now(second.secret, clock))
                is True
            )
        finally:
            await pod_a_client.close()


async def test_concurrent_totp_begin_calls_do_not_silently_clobber_each_other() -> (
    None
):
    async with init(
        RaceMember,
        RaceIdentifier,
        RaceToken,
        RaceSocial,
        RaceFactor,
        RaceRecoveryCode,
    ) as env:
        clock = Clock()
        factor_write = CommandStartedSignal(
            {"update", "findAndModify"}, "auth_race_factors"
        )
        pod_a_client: AsyncMongoClient[Any] = AsyncMongoClient(
            server_dsn(),
            appName=unique_app_name(),
            event_listeners=[factor_write],
        )
        try:
            pod_a_db = pod_a_client[env.database.name]
            auth_a = _make_auth(clock, database=pod_a_db)
            mfa_a = _make_mfa(auth_a)
            auth_b = _make_auth(clock, database=env.database)
            mfa_b = _make_mfa(auth_b)

            ann = await auth_b.register(
                identifiers={"email": "totp-begin-race@example.com"},
                password=PASSWORD,
            )
            await mfa_b.begin_totp(ann, password=PASSWORD)

            async with failpoint(
                pod_a_client,
                data={
                    "failCommands": ["update", "findAndModify"],
                    "blockConnection": True,
                    "blockTimeMS": 500,
                },
            ):
                begin_a = asyncio.create_task(
                    mfa_a.begin_totp(ann, password=PASSWORD)
                )
                await asyncio.wait_for(factor_write.event.wait(), timeout=5.0)
                winner = await mfa_b.begin_totp(ann, password=PASSWORD)

                with pytest.raises(
                    MFAStateError, match="being made right now"
                ) as caught:
                    await begin_a
                assert caught.value.beanie_hint

            # The winner's secret is intact and can be confirmed
            codes = await mfa_b.confirm_totp(
                ann, _code_now(winner.secret, clock)
            )
            assert len(codes) == 10
        finally:
            await pod_a_client.close()


# -- Cancelled / ghost registration races ------------------------------------


async def test_cancelled_register_mid_flight_leaves_no_ghost_user_or_identifier() -> (
    None
):
    async with init(
        RaceMember,
        RaceIdentifier,
        RaceToken,
        RaceSocial,
    ) as env:
        clock = Clock()
        auth = _make_auth(
            clock,
            database=env.database,
            mfa=MFARealm.disabled(),
            identifiers=[Identifiers.email(), Identifiers.username()],
        )

        # Control: normal registration creates one user and both identifiers
        ok_user = await auth.register(
            identifiers={"email": "control@example.com", "username": "ctrl"},
            password=PASSWORD,
            roles=[ADMINISTRATOR.name],
        )
        assert await RaceMember.find_all().count() == 1
        assert await RaceIdentifier.find_all().count() == 2

        entered = asyncio.Event()

        async def block_on_second_identifier() -> None:
            entered.set()
            await asyncio.sleep(10)

        # Block on the second identifier ("username") after "email" is already persisted
        BEFORE_IDENTIFIER_INSERT.append(
            ("username", block_on_second_identifier)
        )

        reg_task = asyncio.create_task(
            auth.register(
                identifiers={
                    "email": "ghost@example.com",
                    "username": "ghost",
                },
                password=PASSWORD,
                roles=[ADMINISTRATOR.name],
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        # Confirm both the user row and the first identifier row exist before cancel
        assert await RaceMember.find_all().count() == 2
        assert (
            await RaceIdentifier.find(
                {"kind": "email", "value": "ghost@example.com"}
            ).count()
            == 1
        )

        reg_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reg_task

        # Neither the ghost user nor the already-inserted first identifier may remain
        assert await RaceMember.find_all().count() == 1
        assert await RaceIdentifier.find_all().count() == 2
        assert await auth.find_user("email", "ghost@example.com") is None
        assert await auth.find_user("username", "ghost") is None

        # Registering the same email and username afterwards succeeds cleanly
        retry_user = await auth.register(
            identifiers={"email": "ghost@example.com", "username": "ghost"},
            password=PASSWORD,
            roles=[ADMINISTRATOR.name],
        )
        assert retry_user.id != ok_user.id
        assert await RaceMember.find_all().count() == 2
        assert await RaceIdentifier.find_all().count() == 4


async def test_ghost_administrator_without_identifier_does_not_count_as_signing_in() -> (
    None
):
    async with init(
        RaceMember,
        RaceIdentifier,
        RaceToken,
        RaceSocial,
    ) as env:
        clock = Clock()
        drop_admin_sync = RoleSync(
            managed=frozenset({ADMINISTRATOR.name}),
            granted=frozenset(),
            keep_last_administrator=True,
        )
        provider = StaticProvider(
            ProviderIdentity(
                provider="corp",
                subject="root-sub",
                email="root@example.com",
                email_verified=True,
                role_sync=drop_admin_sync,
            )
        )
        auth = _make_auth(
            clock,
            database=env.database,
            mfa=MFARealm.disabled(),
            authenticators=[provider],
            link_policy=LinkPolicy(link_by_email=True),
        )

        root = await auth.register(
            identifiers={"email": "root@example.com"},
            password=PASSWORD,
            roles=[ADMINISTRATOR.name],
        )
        await auth.link_account(root, provider.identity)

        # Simulate a hard-killed registration that left a user row with a password hash
        # and administrator role, but zero identifiers, social accounts, or tokens.
        ghost = RaceMember(
            roles=[ADMINISTRATOR.name],
            password_hash=root.password_hash,
            is_active=True,
        )
        await ghost.insert()

        await auth.login_with("corp", "proof", policy="web")
        refreshed_root = await RaceMember.get(root.id)
        assert refreshed_root is not None
        assert ADMINISTRATOR.name in refreshed_root.roles

        # Control: once a second real administrator with an identifier exists, root can lose admin
        await auth.register(
            identifiers={"email": "other-admin@example.com"},
            password=PASSWORD,
            roles=[ADMINISTRATOR.name],
        )
        await auth.login_with("corp", "proof", policy="web")
        refreshed_root_after = await RaceMember.get(root.id)
        assert refreshed_root_after is not None
        assert ADMINISTRATOR.name not in refreshed_root_after.roles

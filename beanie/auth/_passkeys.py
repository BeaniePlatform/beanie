"""Passkeys (WebAuthn) settings, MongoDB storage models, and verification service for `MFA`."""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Generic, TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import IndexModel, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie._b64 import b64url_decode, b64url_encode
from beanie._odm.database_context import Database
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._optional import require
from beanie._time import as_utc, utcnow
from beanie.auth._core import _services
from beanie.auth._models import (
    User,
    UserId,
    bson_user_id,
    normalize_user_id,
)
from beanie.exceptions import (
    AuthSetupError,
    LastSignInMethodError,
    MFAStateError,
    PasskeyError,
)

UserT = TypeVar("UserT", bound=User)

PASSKEY_FACTOR_KIND = "passkey"
CHALLENGE_REGISTRATION = "registration"
CHALLENGE_AUTHENTICATION = "authentication"
DEFAULT_CHALLENGE_TTL = timedelta(minutes=5)
DEFAULT_TIMEOUT_MS = 60_000
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class PasskeyCredential(Document):
    """A registered WebAuthn passkey credential belonging to a user."""

    user_id: UserId
    credential_id: str
    public_key: bytes = Field(repr=False)
    sign_count: int = 0
    transports: list[str] = Field(default_factory=list)
    name: str = ""
    device_type: str = ""
    backed_up: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    last_used_at: datetime | None = None

    class Settings:
        name = "auth_passkey_credentials"
        indexes = [
            IndexModel(
                [("credential_id", 1)],
                name="passkey_credential_id_unique",
                unique=True,
            ),
            IndexModel(
                [("user_id", 1), ("created_at", 1)],
                name="passkey_user_created",
            ),
        ]


class PasskeyChallenge(Document):
    """A single-use, time-bounded WebAuthn challenge stored in MongoDB."""

    handle: str
    purpose: str
    challenge: bytes = Field(repr=False)
    user_id: UserId | None = None
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    used_at: datetime | None = None

    class Settings:
        name = "auth_passkey_challenges"
        indexes = [
            IndexModel(
                [("handle", 1)],
                name="passkey_challenge_handle_unique",
                unique=True,
            ),
            IndexModel(
                [("expires_at", 1)],
                name="passkey_challenge_ttl",
                expireAfterSeconds=0,
            ),
        ]


def _validate_origin(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise AuthSetupError(
            "origin must be a non-empty origin URL",
            hint="Pass an origin URL such as 'https://example.com' or 'http://localhost'.",
        )
    parts = urlsplit(value)
    if not parts.netloc or not parts.hostname:
        raise AuthSetupError(
            f"origin {value!r} must include a host",
            hint="Pass a full origin URL including scheme and host, such as 'https://example.com'.",
        )
    if parts.path or parts.query or parts.fragment:
        raise AuthSetupError(
            f"origin {value!r} must not include a path, query, or fragment",
            hint="Pass only scheme, host, and optional port, such as 'https://example.com'.",
        )
    if parts.scheme == "https":
        return value
    if parts.scheme == "http" and parts.hostname in _LOCAL_HTTP_HOSTS:
        return value
    raise AuthSetupError(
        f"origin {value!r} must use https (or http for localhost/127.0.0.1)",
        hint="Use an 'https://' origin (or 'http://localhost' / 'http://127.0.0.1' for local development).",
    )


class PasskeySettings(BaseModel):
    """Configuration for Passkeys (WebAuthn) inside `MFA`."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", arbitrary_types_allowed=True
    )

    rp_id: str
    origins: tuple[str, ...]
    rp_name: str | None = None
    challenge_ttl: timedelta = DEFAULT_CHALLENGE_TTL
    require_user_verification: bool = True
    discoverable: bool = True
    credential_model: type[PasskeyCredential] = PasskeyCredential
    challenge_model: type[PasskeyChallenge] = PasskeyChallenge

    @field_validator("rp_id")
    @classmethod
    def _check_rp_id(cls, value: str) -> str:
        if (
            not value
            or any(ch.isspace() for ch in value)
            or "://" in value
            or "/" in value
            or ":" in value
        ):
            raise AuthSetupError(
                "rp_id must be a bare domain name without scheme, port, path, or whitespace",
                hint="Pass a bare domain name such as 'example.com' or 'localhost'.",
            )
        return value

    @field_validator("origins", mode="before")
    @classmethod
    def _check_origins(cls, value: Any) -> tuple[str, ...]:
        if isinstance(value, str) or not isinstance(value, Sequence):
            raise AuthSetupError(
                "origins must be a non-empty sequence of origin URLs",
                hint="Pass a list or tuple of origin URLs, such as ['https://example.com'].",
            )
        if not value:
            raise AuthSetupError(
                "origins must contain at least one origin URL",
                hint="Pass at least one origin URL, such as ['https://example.com'].",
            )
        return tuple(_validate_origin(item) for item in value)

    @field_validator("challenge_ttl")
    @classmethod
    def _check_challenge_ttl(cls, value: timedelta) -> timedelta:
        if value <= timedelta(0):
            raise AuthSetupError(
                "challenge_ttl must be a positive timedelta",
                hint="Pass a positive timedelta such as timedelta(minutes=5).",
            )
        return value


@dataclass(frozen=True, slots=True)
class PasskeyChallengeOptions:
    """Challenge handle and WebAuthn options dict returned by begin methods."""

    handle: str
    options: dict[str, Any]


@dataclass(frozen=True, slots=True, kw_only=True)
class PasskeyAuthentication(Generic[UserT]):
    """Verified passkey authentication outcome."""

    user: UserT
    credential: PasskeyCredential
    amr: tuple[str, ...]
    user_verified: bool


def _load_webauthn() -> tuple[Any, Any, Any]:
    webauthn = require("webauthn")
    structs = require("webauthn.helpers.structs")
    exceptions = require("webauthn.helpers.exceptions")
    return webauthn, structs, exceptions


def _translate_webauthn_error(error: Exception) -> PasskeyError:
    text = str(error).lower()
    if "origin" in text:
        return PasskeyError(
            "passkey origin did not match configured origins",
            hint="Ensure the browser origin matches PasskeySettings.origins.",
        )
    if "rp id" in text or "rp_id" in text:
        return PasskeyError(
            "passkey rp_id did not match configured relying party",
            hint="Ensure the client rp_id matches PasskeySettings.rp_id.",
        )
    if "challenge" in text:
        return PasskeyError(
            "passkey challenge did not match expected challenge",
            hint="Complete the ceremony using the challenge returned by begin.",
        )
    if "user verification" in text:
        return PasskeyError(
            "passkey user verification (UV) was required but not set",
            hint="Complete user verification on the authenticator or adjust require_user_verification.",
        )
    if (
        "user present" in text
        or "user presence" in text
        or "not present" in text
    ):
        return PasskeyError(
            "passkey user presence (UP) was required but not set",
            hint="Confirm user presence on the authenticator and try again.",
        )
    if "sign count" in text:
        return PasskeyError(
            "passkey sign_count did not increase (possible cloned or replayed authenticator)",
            hint="Remove the suspected cloned passkey with passkey_remove and register a new one.",
        )
    if "signature" in text:
        return PasskeyError(
            "passkey signature verification failed",
            hint="Verify the assertion signature came from the registered passkey.",
        )
    return PasskeyError(
        f"passkey verification failed: {error}",
        hint="Start a new ceremony with the matching begin method and retry.",
    )


def _extract_credential_id(response: Mapping[str, Any] | str) -> str:
    payload: Any = response
    if isinstance(response, str):
        try:
            payload = json.loads(response)
        except json.JSONDecodeError as error:
            raise PasskeyError(
                "passkey response is not valid JSON",
                hint="Pass the JSON object or string returned by navigator.credentials.get().",
            ) from error
    if not isinstance(payload, Mapping):
        raise PasskeyError(
            "passkey response must be a JSON object or mapping",
            hint="Pass the credential response dict or JSON string from the browser.",
        )
    raw = payload.get("id") or payload.get("rawId")
    if not isinstance(raw, str) or not raw:
        raise PasskeyError(
            "passkey response is missing credential id",
            hint="Pass the complete credential assertion object returned by the browser.",
        )
    return raw


def _extract_transports(
    response: Mapping[str, Any] | str,
    explicit: Sequence[str] | None,
) -> list[str]:
    if explicit is not None:
        return [str(item) for item in explicit]
    payload: Mapping[str, Any] = (
        json.loads(response) if isinstance(response, str) else response
    )
    found = payload["response"].get("transports")
    if isinstance(found, list):
        return [str(item) for item in found if isinstance(item, str)]
    return []


def _amr_for(verified: Any) -> tuple[str, ...]:
    device_type = getattr(verified.credential_device_type, "value", "")
    key_kind = (
        "swk"
        if (device_type == "multi_device" or verified.credential_backed_up)
        else "hwk"
    )
    if verified.user_verified:
        return (key_kind, "user", "mfa")
    return (key_kind,)


class _PasskeyService(Generic[UserT]):
    """Internal passkey ceremony service owned by `MFA`."""

    def __init__(self, mfa: Any, settings: PasskeySettings) -> None:
        self._mfa = mfa
        self.settings = settings

    def _db(self) -> AsyncDatabase[Any]:
        return self._mfa._pinned_database()

    def _now(self) -> datetime:
        return _services.now(self._mfa.auth)

    @wrap_driver_errors
    async def has_credentials(self, user: Any) -> bool:
        collection = self.settings.credential_model.get_pymongo_collection(
            self._db()
        )
        found = await collection.find_one(
            {"user_id": bson_user_id(user.id)}, {"_id": 1}
        )
        return found is not None

    @wrap_driver_errors
    async def _sync_passkey_factor(self, user: Any, *, now: datetime) -> None:
        """Ensure a confirmed `Factor(kind='passkey')` exists for cross-process `MFARealm` and proof tracking."""
        collection = self._mfa.factor_model.get_pymongo_collection(self._db())
        stamp = secrets.token_hex(16)
        await collection.update_one(
            {"user_id": bson_user_id(user.id), "kind": PASSKEY_FACTOR_KIND},
            {
                "$set": {
                    "sealed": stamp,
                    "confirmed_at": now,
                },
                "$setOnInsert": {
                    "user_id": bson_user_id(user.id),
                    "kind": PASSKEY_FACTOR_KIND,
                    "last_step": None,
                    "failures": [],
                    "locked_until": None,
                    "used_proofs": [],
                    "created_at": now,
                },
            },
            upsert=True,
        )

    @wrap_driver_errors
    async def _drop_passkey_factor_if_empty(self, user: Any) -> None:
        collection = self._mfa.factor_model.get_pymongo_collection(self._db())
        factor = await collection.find_one(
            {"user_id": bson_user_id(user.id), "kind": PASSKEY_FACTOR_KIND},
            {"_id": 1, "sealed": 1},
        )
        if factor is None or await self.has_credentials(user):
            return
        await collection.delete_one(
            {"_id": factor["_id"], "sealed": factor.get("sealed", "")}
        )

    @wrap_driver_errors
    async def _store_challenge(
        self,
        *,
        purpose: str,
        challenge: bytes,
        user_id: Any,
    ) -> str:
        now = self._now()
        handle = secrets.token_urlsafe(32)
        with Database(self._db()):
            await self.settings.challenge_model(
                handle=handle,
                purpose=purpose,
                challenge=challenge,
                user_id=user_id,
                created_at=now,
                expires_at=now + self.settings.challenge_ttl,
            ).insert()
        return handle

    @wrap_driver_errors
    async def _consume_challenge(
        self,
        *,
        handle: str,
        expected_purpose: str,
        expected_user_id: Any,
    ) -> dict[str, Any]:
        now = self._now()
        collection = self.settings.challenge_model.get_pymongo_collection(
            self._db()
        )
        doc = await collection.find_one_and_update(
            {
                "handle": handle,
                "purpose": expected_purpose,
                "used_at": None,
                "expires_at": {"$gt": now},
            },
            {"$set": {"used_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if doc is None:
            existing = await collection.find_one({"handle": handle})
            if existing is None:
                raise PasskeyError(
                    "passkey challenge handle was not found",
                    hint=f"Start a new ceremony with passkey_{expected_purpose}_begin.",
                )
            if existing.get("purpose") != expected_purpose:
                raise PasskeyError(
                    f"passkey challenge purpose mismatch: expected {expected_purpose}",
                    hint=f"Start the ceremony with passkey_{expected_purpose}_begin.",
                )
            if existing.get("used_at") is not None:
                raise PasskeyError(
                    "passkey challenge was already used (replayed)",
                    hint=f"Start a new ceremony with passkey_{expected_purpose}_begin.",
                )
            raise PasskeyError(
                "passkey challenge has expired",
                hint=f"Start a new ceremony with passkey_{expected_purpose}_begin before challenge_ttl elapses.",
            )
        bound_user_id = normalize_user_id(doc.get("user_id"))
        if (
            bound_user_id is not None
            and expected_user_id is not None
            and bound_user_id != expected_user_id
        ):
            raise PasskeyError(
                "passkey challenge belongs to a different user",
                hint="Use the challenge handle issued for the active user.",
            )
        return doc

    async def registration_begin(
        self,
        user: Any,
        *,
        user_display_name: str | None = None,
    ) -> PasskeyChallengeOptions:
        webauthn, structs, _ = _load_webauthn()
        existing = await self.list_credentials(user)
        exclude = [
            structs.PublicKeyCredentialDescriptor(
                id=b64url_decode(item.credential_id)
            )
            for item in existing
        ]
        account_name = await self._mfa._account_name(user)
        uv = (
            structs.UserVerificationRequirement.REQUIRED
            if self.settings.require_user_verification
            else structs.UserVerificationRequirement.PREFERRED
        )
        rk = (
            structs.ResidentKeyRequirement.REQUIRED
            if self.settings.discoverable
            else structs.ResidentKeyRequirement.PREFERRED
        )
        selection = structs.AuthenticatorSelectionCriteria(
            resident_key=rk,
            user_verification=uv,
        )
        options_obj = webauthn.generate_registration_options(
            rp_id=self.settings.rp_id,
            rp_name=self.settings.rp_name or self._mfa.issuer,
            user_id=str(user.id).encode("utf-8"),
            user_name=account_name,
            user_display_name=user_display_name or account_name,
            timeout=DEFAULT_TIMEOUT_MS,
            attestation=structs.AttestationConveyancePreference.NONE,
            authenticator_selection=selection,
            exclude_credentials=exclude,
        )
        handle = await self._store_challenge(
            purpose=CHALLENGE_REGISTRATION,
            challenge=options_obj.challenge,
            user_id=user.id,
        )
        options_dict: dict[str, Any] = json.loads(
            webauthn.options_to_json(options_obj)
        )
        return PasskeyChallengeOptions(handle=handle, options=options_dict)

    @wrap_driver_errors
    async def registration_complete(
        self,
        user: Any,
        *,
        handle: str,
        response: Mapping[str, Any] | str,
        name: str = "",
        transports: Sequence[str] | None = None,
    ) -> PasskeyCredential:
        webauthn, _, exceptions = _load_webauthn()
        challenge_doc = await self._consume_challenge(
            handle=handle,
            expected_purpose=CHALLENGE_REGISTRATION,
            expected_user_id=user.id,
        )
        try:
            verified = webauthn.verify_registration_response(
                credential=response,
                expected_challenge=bytes(challenge_doc["challenge"]),
                expected_rp_id=self.settings.rp_id,
                expected_origin=list(self.settings.origins),
                require_user_presence=True,
                require_user_verification=self.settings.require_user_verification,
            )
        except exceptions.WebAuthnException as error:
            raise _translate_webauthn_error(error) from error

        now = self._now()
        credential_id_b64 = b64url_encode(verified.credential_id)
        cred = self.settings.credential_model(
            user_id=user.id,
            credential_id=credential_id_b64,
            public_key=verified.credential_public_key,
            sign_count=verified.sign_count,
            transports=_extract_transports(response, transports),
            name=name,
            device_type=verified.credential_device_type.value,
            backed_up=verified.credential_backed_up,
            created_at=now,
            last_used_at=None,
        )
        await self._sync_passkey_factor(user, now=now)
        with Database(self._db()):
            try:
                await cred.insert()
            except DuplicateKeyError as error:
                await self._drop_passkey_factor_if_empty(user)
                raise PasskeyError(
                    "passkey credential is already registered",
                    hint="Use a new authenticator or remove the existing credential first.",
                ) from error
        await self._sync_passkey_factor(user, now=now)
        return cred

    async def authentication_begin(
        self,
        user: Any | None = None,
    ) -> PasskeyChallengeOptions:
        webauthn, structs, _ = _load_webauthn()
        allow: list[Any] | None = None
        user_id: Any = None
        if user is not None:
            user_id = user.id
            credentials = await self.list_credentials(user)
            if not credentials:
                raise MFAStateError(
                    "this person has no passkeys registered",
                    hint="Register a passkey with passkey_registration_begin first.",
                )
            allow = [
                structs.PublicKeyCredentialDescriptor(
                    id=b64url_decode(item.credential_id)
                )
                for item in credentials
            ]
        uv = (
            structs.UserVerificationRequirement.REQUIRED
            if self.settings.require_user_verification
            else structs.UserVerificationRequirement.PREFERRED
        )
        options_obj = webauthn.generate_authentication_options(
            rp_id=self.settings.rp_id,
            timeout=DEFAULT_TIMEOUT_MS,
            allow_credentials=allow,
            user_verification=uv,
        )
        handle = await self._store_challenge(
            purpose=CHALLENGE_AUTHENTICATION,
            challenge=options_obj.challenge,
            user_id=user_id,
        )
        options_dict: dict[str, Any] = json.loads(
            webauthn.options_to_json(options_obj)
        )
        return PasskeyChallengeOptions(handle=handle, options=options_dict)

    @wrap_driver_errors
    async def authentication_complete(
        self,
        *,
        handle: str,
        response: Mapping[str, Any] | str,
        user: Any | None = None,
    ) -> PasskeyAuthentication[UserT]:
        webauthn, _, exceptions = _load_webauthn()
        expected_user_id = user.id if user is not None else None
        challenge_doc = await self._consume_challenge(
            handle=handle,
            expected_purpose=CHALLENGE_AUTHENTICATION,
            expected_user_id=expected_user_id,
        )
        credential_id_b64 = _extract_credential_id(response)
        with Database(self._db()):
            cred = await self.settings.credential_model.find_one(
                {"credential_id": credential_id_b64}
            )
        if cred is None:
            raise PasskeyError(
                "unknown passkey credential",
                hint="Register this passkey with passkey_registration_begin before authenticating.",
            )
        bound_user_id = normalize_user_id(challenge_doc.get("user_id"))
        required_user_id = (
            expected_user_id if expected_user_id is not None else bound_user_id
        )
        if required_user_id is not None and cred.user_id != required_user_id:
            raise PasskeyError(
                "passkey credential does not belong to this user",
                hint="Authenticate with a passkey registered to the active user.",
            )
        with Database(_services.pinned_database(self._mfa.auth)):
            found_user = await self._mfa.auth.user_model.get(cred.user_id)
        if found_user is None:
            raise PasskeyError(
                "passkey credential owner account was not found",
                hint="Verify the user account still exists before authenticating.",
            )
        if not found_user.is_active:
            raise PasskeyError(
                "passkey authentication refused for inactive user account",
                hint="Enable the user account (is_active=True) before signing in.",
            )

        try:
            verified = webauthn.verify_authentication_response(
                credential=response,
                expected_challenge=bytes(challenge_doc["challenge"]),
                expected_rp_id=self.settings.rp_id,
                expected_origin=list(self.settings.origins),
                credential_public_key=cred.public_key,
                credential_current_sign_count=cred.sign_count,
                require_user_verification=self.settings.require_user_verification,
            )
        except exceptions.WebAuthnException as error:
            raise _translate_webauthn_error(error) from error

        now = self._now()
        new_count = verified.new_sign_count
        cred_collection = (
            self.settings.credential_model.get_pymongo_collection(self._db())
        )
        update_filter: dict[str, Any] = {"_id": cred.id}
        if new_count > 0 or cred.sign_count > 0:
            update_filter["sign_count"] = {"$lt": new_count}
        updated_doc = await cred_collection.find_one_and_update(
            update_filter,
            {
                "$set": {
                    "sign_count": new_count,
                    "last_used_at": now,
                    "backed_up": verified.credential_backed_up,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated_doc is None:
            raise PasskeyError(
                "passkey sign_count did not increase (possible cloned or replayed authenticator)",
                hint="Remove the suspected cloned passkey with passkey_remove and register a new one.",
            )
        updated_cred = self.settings.credential_model.model_validate(
            updated_doc
        )
        updated_cred.created_at = as_utc(updated_cred.created_at)
        updated_cred.last_used_at = as_utc(now)
        await self._sync_passkey_factor(found_user, now=now)
        return PasskeyAuthentication(
            user=found_user,
            credential=updated_cred,
            amr=_amr_for(verified),
            user_verified=verified.user_verified,
        )

    @wrap_driver_errors
    async def list_credentials(self, user: Any) -> list[PasskeyCredential]:
        with Database(self._db()):
            return (
                await self.settings.credential_model.find({"user_id": user.id})
                .sort("+created_at")
                .to_list()
            )

    @wrap_driver_errors
    async def remove_credential(self, user: Any, credential_id: str) -> bool:
        collection = self.settings.credential_model.get_pymongo_collection(
            self._db()
        )
        uid = bson_user_id(user.id)
        if user.password_hash is None:
            rows = await collection.find(
                {"user_id": uid}, {"credential_id": 1}
            ).to_list()
            cred_ids = [row["credential_id"] for row in rows]
            if credential_id not in cred_ids:
                return False
            if len(cred_ids) == 1:
                has_social = bool(
                    self._mfa.auth.authenticators
                    and await self._mfa.auth.social_accounts(user)
                )
                if not has_social:
                    raise LastSignInMethodError(
                        "this passkey is the only way to sign in; set a "
                        "password or link another account first",
                        hint="Set a password, link a provider account, or register another passkey before removing this one.",
                    )
        result = await collection.delete_one(
            {
                "user_id": uid,
                "credential_id": credential_id,
            }
        )
        if result.deleted_count != 1:
            return False
        await self._drop_passkey_factor_if_empty(user)
        await _services.invalidate_jwts(self._mfa.auth, user)
        return True

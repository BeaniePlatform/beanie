"""End-to-end public-API scenarios for Dimension 2 (data types, models, ODM features)."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import cbor2
import httpx2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from pydantic import BaseModel, Field, ValidationError

from beanie import Document
from beanie._rights import Right
from beanie.auth import (
    MFA,
    Auth,
    Bearer,
    Factor,
    Identifier,
    IdentifierKind,
    Identifiers,
    LinkPolicy,
    LinkSettings,
    MFARealm,
    PasskeyChallenge,
    PasskeyCredential,
    PasskeySettings,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    RightsSettings,
    Role,
    RoleSync,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.exceptions import (
    IdentifierError,
    IdentifierTakenError,
    PasskeyError,
)
from beanie.fastapi import add_beanie_error_handlers
from beanie.fields import BackLink, Link, Sensitive
from tests.support.auth_providers import DEFAULT_START, MovableClock
from tests.support.database import init

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
SECRET = "b secret of at least 32 bytes, ok!"


# ---- Shared-shape helpers (each test declares its own Document models below) -


class DataIdentifier(Identifier):
    class Settings:
        name = "scenario_data_identifiers"
        indexes = Identifier.Settings.indexes


class DataToken(Token):
    class Settings:
        name = "scenario_data_tokens"
        indexes = Token.Settings.indexes


class DataSocial(SocialAccount):
    class Settings:
        name = "scenario_data_socials"
        indexes = SocialAccount.Settings.indexes


class DataFactor(Factor):
    class Settings:
        name = "scenario_data_factors"
        indexes = Factor.Settings.indexes


class DataRecoveryCode(RecoveryCode):
    class Settings:
        name = "scenario_data_recovery_codes"
        indexes = RecoveryCode.Settings.indexes


class DataPasskeyCredential(PasskeyCredential):
    class Settings:
        name = "scenario_data_passkey_creds"
        indexes = PasskeyCredential.Settings.indexes


class DataPasskeyChallenge(PasskeyChallenge):
    class Settings:
        name = "scenario_data_passkey_challenges"
        indexes = PasskeyChallenge.Settings.indexes


# ---- AUTH-19 models ----------------------------------------------------------


class OrgOid(Document):
    title: str

    class Settings:
        name = "scenario_data_org_oid"


class OrgUuid(Document):
    id: UUID = Field(default_factory=uuid4)
    title: str
    members: list[BackLink[LinkedUser]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "org_uuid"},
    )

    class Settings:
        name = "scenario_data_org_uuid"


class LinkedUser(User):
    org_oid: Link[OrgOid] | None = None
    org_uuid: Link[OrgUuid] | None = None

    class Settings:
        name = "scenario_data_linked_users"


# ---- AUTH-20 models ----------------------------------------------------------


class TierEnum(StrEnum):
    FREE = "free"
    PRO = "pro"


class ProfilePart(BaseModel):
    bio: str
    level: int


class RichUser(User):
    balance: Decimal = Decimal("0")
    joined_utc: datetime = Field(default_factory=lambda: DEFAULT_START)
    joined_naive: datetime = Field(
        default_factory=lambda: datetime(2090, 1, 1, 12, 0)
    )
    ext_id: UUID = Field(default_factory=uuid4)
    tier: TierEnum = TierEnum.FREE
    tags: list[str] = Field(default_factory=list)
    meta: dict[str, int] = Field(default_factory=dict)
    profile: ProfilePart = Field(
        default_factory=lambda: ProfilePart(bio="", level=0)
    )

    class Settings:
        name = "scenario_data_rich_users"


# ---- AUTH-21 models ----------------------------------------------------------


class KeepNullUser(User):
    nickname: str | None = None

    class Settings:
        name = "scenario_data_keep_null_users"
        keep_nulls = True


class DropNullUser(User):
    nickname: str | None = None

    class Settings:
        name = "scenario_data_drop_null_users"
        keep_nulls = False


# ---- AUTH-22 model -----------------------------------------------------------


class SecretFieldUser(User):
    tax_id: Sensitive[str] = Sensitive("")

    class Settings:
        name = "scenario_data_secret_field_users"


# ---- AUTH-23 models ----------------------------------------------------------


class StatelessUser(User):
    class Settings:
        name = "scenario_data_stateless_users"
        use_state_management = False


class StatefulUser(User):
    class Settings:
        name = "scenario_data_stateful_users"
        use_state_management = True


# ---- AUTH-25 model -----------------------------------------------------------


class SoftUser(User):
    class Settings:
        name = "scenario_data_soft_users"
        use_soft_delete = True


# ---- AUTH-27 model -----------------------------------------------------------


class AliasedUser(User):
    org: str = Field("", alias="org_name")
    ephemeral_note: str = Field("", exclude=True)

    class Settings:
        name = "scenario_data_aliased_users"


# ---- AUTH-28 model -----------------------------------------------------------


class BadgeMember(User):
    class Settings:
        name = "scenario_data_badge_members"


# ---- Minimal WebAuthn ECDSA P-256 authenticator for AUTH-25 ------------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class LocalPasskeyDevice:
    def __init__(self) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = b"soft-user-cred-01"
        self.sign_count = 0
        nums = self._key.public_key().public_numbers()
        self._cose = cbor2.dumps(
            {
                1: 2,
                3: -7,
                -1: 1,
                -2: nums.x.to_bytes(32, "big"),
                -3: nums.y.to_bytes(32, "big"),
            }
        )

    def register(self, options: dict[str, Any], origin: str) -> dict[str, Any]:
        rp_hash = hashlib.sha256(options["rp"]["id"].encode()).digest()
        flags = 0x40 | 0x01 | 0x04
        attested = (
            bytes(16)
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self._cose
        )
        auth_data = rp_hash + bytes([flags]) + struct.pack(">I", 0) + attested
        attestation = cbor2.dumps(
            {"fmt": "none", "attStmt": {}, "authData": auth_data}
        )
        client_data = json.dumps(
            {
                "type": "webauthn.create",
                "challenge": options["challenge"],
                "origin": origin,
            }
        ).encode()
        cred_b64 = _b64url(self.credential_id)
        return {
            "id": cred_b64,
            "rawId": cred_b64,
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data),
                "attestationObject": _b64url(attestation),
                "transports": ["internal"],
            },
        }

    def authenticate(
        self, options: dict[str, Any], origin: str
    ) -> dict[str, Any]:
        self.sign_count += 1
        rp_hash = hashlib.sha256(options["rpId"].encode()).digest()
        flags = 0x01 | 0x04
        auth_data = (
            rp_hash + bytes([flags]) + struct.pack(">I", self.sign_count)
        )
        client_data = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": options["challenge"],
                "origin": origin,
            }
        ).encode()
        signed = auth_data + hashlib.sha256(client_data).digest()
        sig = self._key.sign(signed, ec.ECDSA(hashes.SHA256()))
        cred_b64 = _b64url(self.credential_id)
        return {
            "id": cred_b64,
            "rawId": cred_b64,
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64url(client_data),
                "authenticatorData": _b64url(auth_data),
                "signature": _b64url(sig),
            },
        }


class RoleSyncAuthenticator:
    name = "corp"

    def __init__(self, email: str) -> None:
        self._email = email

    async def identify(self, proof: str) -> ProviderIdentity | None:
        if proof != "ok":
            return None
        return ProviderIdentity(
            provider="corp",
            subject="corp-sub-1",
            email=self._email,
            email_verified=True,
            role_sync=RoleSync(
                managed=frozenset({"editor"}),
                granted=frozenset({"editor"}),
            ),
        )


# AUTH-19
async def test_user_links_and_backlinks_across_objectid_and_uuid_orgs() -> (
    None
):
    async with init(OrgOid, OrgUuid, LinkedUser, DataIdentifier, DataToken):
        auth = Auth(
            user_model=LinkedUser,
            identifier_model=DataIdentifier,
            token_model=DataToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            mfa=MFARealm.disabled(),
        )
        org1 = await OrgOid(title="Oid Org").insert()
        org2 = await OrgUuid(title="Uuid Org").insert()

        user = await auth.register(
            identifiers={"email": "a@example.com"},
            password=PASSWORD,
            org_oid=org1,
            org_uuid=org2,
        )
        authed = await auth.authenticate("a@example.com", PASSWORD)
        assert authed is not None
        assert authed.id == user.id

        issued = await auth.login(authed, policy="web")
        identified = await auth.identify(
            RequestInfo(cookies={"beanie_session": issued.token})
        )
        assert identified.principal is not None
        assert identified.principal.user.id == user.id

        loaded_user = await LinkedUser.get(user.id, fetch_links=True)
        assert loaded_user is not None
        assert isinstance(loaded_user.org_oid, OrgOid)
        assert loaded_user.org_oid.title == "Oid Org"
        assert isinstance(loaded_user.org_uuid, OrgUuid)
        assert loaded_user.org_uuid.id == org2.id
        assert loaded_user.org_uuid.title == "Uuid Org"

        loaded_org = await OrgUuid.get(org2.id, fetch_links=True)
        assert loaded_org is not None
        assert len(loaded_org.members) == 1
        assert isinstance(loaded_org.members[0], LinkedUser)
        assert loaded_org.members[0].id == user.id


# AUTH-20
async def test_rich_user_types_persist_and_serialize_via_fastapi_me() -> None:
    async with init(RichUser, DataIdentifier, DataToken):
        auth = Auth(
            user_model=RichUser,
            identifier_model=DataIdentifier,
            token_model=DataToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            mfa=MFARealm.disabled(),
        )
        ext_id = uuid4()
        joined_utc = datetime(2090, 5, 1, 14, 30, tzinfo=UTC)
        joined_naive = datetime(2090, 5, 1, 9, 15)
        user = await auth.register(
            identifiers={"email": "rich@example.com"},
            password=PASSWORD,
            balance=Decimal("123.45"),
            joined_utc=joined_utc,
            joined_naive=joined_naive,
            ext_id=ext_id,
            tier=TierEnum.PRO,
            tags=["alpha", "beta"],
            meta={"score": 42},
            profile=ProfilePart(bio="Engineer", level=7),
        )

        app = FastAPI()
        add_beanie_error_handlers(app)
        fa = FastAPIAuth(
            auth,
            public_fields=(
                "balance",
                "joined_utc",
                "joined_naive",
                "ext_id",
                "tier",
                "tags",
                "meta",
                "profile",
            ),
        )
        app.include_router(fa.router(), prefix="/auth")

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://app.example.test",
        ) as client:
            login = await client.post(
                "/auth/login",
                json={"identifier": "rich@example.com", "password": PASSWORD},
            )
            assert login.status_code == 204
            me = await client.get("/auth/me")
            assert me.status_code == 200
            body = me.json()
            assert body["balance"] == "123.45"
            assert body["ext_id"] == str(ext_id)
            assert body["tier"] == "pro"
            assert body["tags"] == ["alpha", "beta"]
            assert body["meta"] == {"score": 42}
            assert body["profile"] == {"bio": "Engineer", "level": 7}
            assert "password_hash" not in body

        authed = await auth.authenticate("rich@example.com", PASSWORD)
        reloaded = await RichUser.get(user.id)
        for inst in (authed, reloaded):
            assert inst is not None
            assert inst.balance == Decimal("123.45")
            assert inst.ext_id == ext_id
            assert inst.tier is TierEnum.PRO
            assert inst.profile == ProfilePart(bio="Engineer", level=7)
            assert inst.joined_naive == joined_naive


# AUTH-21
async def test_keep_nulls_and_drop_nulls_and_key_absent_user_rows() -> None:
    async with init(
        KeepNullUser, DropNullUser, DataIdentifier, DataToken
    ) as db:
        for model, email, expect_key in (
            (KeepNullUser, "keep@example.com", True),
            (DropNullUser, "drop@example.com", False),
        ):
            auth: Auth[Any] = Auth(
                user_model=model,
                identifier_model=DataIdentifier,
                token_model=DataToken,
                identifiers=[Identifiers.email()],
                hasher=PasswordHasher(scrypt_n=2**12),
                mfa=MFARealm.disabled(),
            )
            user = await auth.register(
                identifiers={"email": email},
                password=PASSWORD,
                nickname="ann",
            )
            user.nickname = None
            await user.save()

            raw = await db.database[model.Settings.name].find_one(
                {"_id": user.id}
            )
            assert raw is not None
            if expect_key:
                assert "nickname" in raw
                assert raw["nickname"] is None
            else:
                assert "nickname" not in raw

            authed = await auth.authenticate(email, PASSWORD)
            assert authed is not None
            assert authed.nickname is None
            issued = await auth.login(authed, policy="web")
            identified = await auth.identify(
                RequestInfo(cookies={"beanie_session": issued.token})
            )
            assert identified.principal is not None
            assert identified.principal.user.nickname is None

            app = FastAPI()
            add_beanie_error_handlers(app)
            fa = FastAPIAuth(auth, public_fields=("nickname",))
            app.include_router(fa.router(), prefix="/auth")
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="https://app.example.test",
            ) as client:
                await client.post(
                    "/auth/login",
                    json={"identifier": email, "password": PASSWORD},
                )
                me = await client.get("/auth/me")
                assert me.status_code == 200
                assert me.json()["nickname"] is None

        # Raw-inserted row omitting the nickname key entirely
        hasher = PasswordHasher(scrypt_n=2**12)
        raw_res = await db.database[KeepNullUser.Settings.name].insert_one(
            {
                "password_hash": hasher.hash(PASSWORD),
                "is_active": True,
                "roles": [],
            }
        )
        await DataIdentifier(
            user_id=raw_res.inserted_id,
            kind="email",
            value="absent@example.com",
        ).insert()
        keep_auth = Auth(
            user_model=KeepNullUser,
            identifier_model=DataIdentifier,
            token_model=DataToken,
            identifiers=[Identifiers.email()],
            hasher=hasher,
            mfa=MFARealm.disabled(),
        )
        absent_user = await keep_auth.authenticate(
            "absent@example.com", PASSWORD
        )
        assert absent_user is not None
        assert absent_user.nickname is None


# AUTH-22
async def test_sensitive_field_redacted_in_repr_and_fastapi_me() -> None:
    async with init(SecretFieldUser, DataIdentifier, DataToken):
        auth = Auth(
            user_model=SecretFieldUser,
            identifier_model=DataIdentifier,
            token_model=DataToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "s@example.com"},
            password=PASSWORD,
            tax_id=Sensitive("999-00-1111"),
        )
        assert "Sensitive('[redacted]')" in repr(user)
        assert "999-00-1111" not in repr(user)
        assert user.tax_id.reveal() == "999-00-1111"

        # Default adapter omits tax_id and password_hash
        app_default = FastAPI()
        add_beanie_error_handlers(app_default)
        app_default.include_router(FastAPIAuth(auth).router(), prefix="/auth")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app_default),
            base_url="https://app.example.test",
        ) as client:
            await client.post(
                "/auth/login",
                json={"identifier": "s@example.com", "password": PASSWORD},
            )
            me = await client.get("/auth/me")
            assert me.status_code == 200
            body = me.json()
            assert "tax_id" not in body
            assert "password_hash" not in body

        # Adapter with public_fields=("tax_id",) redacts Sensitive value
        app_public = FastAPI()
        add_beanie_error_handlers(app_public)
        app_public.include_router(
            FastAPIAuth(auth, public_fields=("tax_id",)).router(),
            prefix="/auth",
        )
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app_public),
            base_url="https://app.example.test",
        ) as client:
            await client.post(
                "/auth/login",
                json={"identifier": "s@example.com", "password": PASSWORD},
            )
            me = await client.get("/auth/me")
            assert me.status_code == 200
            body = me.json()
            assert body["tax_id"] == "[redacted]"
            assert "999-00-1111" not in me.text


# AUTH-23
async def test_stateless_and_stateful_users_full_auth_lifecycle() -> None:
    async with init(
        StatelessUser, StatefulUser, DataIdentifier, DataToken, DataSocial
    ):
        for model, email in (
            (StatelessUser, "stateless@example.com"),
            (StatefulUser, "stateful@example.com"),
        ):
            clock = MovableClock(DEFAULT_START)
            reset_links: list[str] = []
            auth: Auth[Any] = Auth(
                user_model=model,
                identifier_model=DataIdentifier,
                token_model=DataToken,
                identifiers=[Identifiers.email()],
                hasher=PasswordHasher(scrypt_n=2**12),
                clock=clock,
                secrets=Secrets(current=SECRET),
                links=LinkSettings(
                    on_reset_requested=lambda u, link, buf=reset_links: (
                        buf.append(link)
                    )
                ),
                rights=RightsSettings(
                    roles=[
                        Role(name="editor", rights={Right.READ, Right.EDIT})
                    ]
                ),
                social=SocialSettings(
                    social_model=DataSocial,
                    authenticators=[RoleSyncAuthenticator(email)],
                    link_policy=LinkPolicy(create=True, link_by_email=True),
                ),
                mfa=MFARealm.disabled(),
            )

            user = await auth.register(
                identifiers={"email": email}, password=PASSWORD
            )
            # Mark email verified so login_with links cleanly
            ident = await DataIdentifier.find_one({"user_id": user.id})
            assert ident is not None
            await ident.set({DataIdentifier.verified_at: clock.now})

            authed = await auth.authenticate(email, PASSWORD)
            assert authed is not None

            await auth.login(authed, policy="web")
            after_login = await model.get(user.id)
            assert after_login is not None
            assert after_login.last_login is not None

            clock.advance(seconds=10)
            await auth.set_password(after_login, "a second long password")
            after_pw = await model.get(user.id)
            assert after_pw is not None
            assert after_pw.tokens_valid_after is not None

            await auth.request_reset(email)
            assert len(reset_links) == 1
            after_reset = await auth.reset_password(
                reset_links[0], "a third long password"
            )
            assert after_reset is not None
            assert (
                await auth.authenticate(email, "a third long password")
                is not None
            )

            issued_social = await auth.login_with("corp", "ok")
            assert issued_social is not None
            reloaded = await model.get(user.id)
            assert reloaded is not None
            assert "editor" in reloaded.roles


# AUTH-25
async def test_soft_deleted_user_blocked_across_credentials_and_restored() -> (
    None
):
    async with init(
        SoftUser,
        DataIdentifier,
        DataToken,
        DataFactor,
        DataRecoveryCode,
        DataPasskeyCredential,
        DataPasskeyChallenge,
    ):
        clock = MovableClock(DEFAULT_START)
        reset_links: list[str] = []
        auth = Auth(
            user_model=SoftUser,
            identifier_model=DataIdentifier,
            token_model=DataToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            clock=clock,
            secrets=Secrets(current=SECRET),
            links=LinkSettings(
                on_reset_requested=lambda u, link: reset_links.append(link)
            ),
            tokens=TokenSettings(
                policies={"web": Session(), "api": Bearer(ttl=None)}
            ),
            mfa=MFARealm.required(factor_model=DataFactor),
        )
        mfa: MFA[SoftUser] = MFA(
            auth,
            issuer="Acme",
            recovery_model=DataRecoveryCode,
            passkeys=PasskeySettings(
                rp_id="example.com",
                origins=("https://example.com",),
                credential_model=DataPasskeyCredential,
                challenge_model=DataPasskeyChallenge,
            ),
        )
        ann = await auth.register(
            identifiers={"email": "soft@example.com"}, password=PASSWORD
        )
        web = await auth.login(ann, policy="web")
        api = await auth.login(ann, policy="api")

        device = LocalPasskeyDevice()
        reg_opts = await mfa.passkey_registration_begin(ann, password=PASSWORD)
        await mfa.passkey_registration_complete(
            ann,
            handle=reg_opts.handle,
            response=device.register(reg_opts.options, "https://example.com"),
        )
        auth_opts = await mfa.passkey_authentication_begin(ann)

        # Soft-delete ann
        await ann.delete()

        assert await auth.authenticate("soft@example.com", PASSWORD) is None
        assert (
            await auth.identify(
                RequestInfo(cookies={"beanie_session": web.token})
            )
        ).principal is None
        assert (
            await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {api.token}"})
            )
        ).principal is None
        await auth.request_reset("soft@example.com")
        assert reset_links == []

        with pytest.raises(PasskeyError):
            await mfa.passkey_authentication_complete(
                handle=auth_opts.handle,
                response=device.authenticate(
                    auth_opts.options, "https://example.com"
                ),
            )

        with pytest.raises(IdentifierTakenError):
            await auth.register(
                identifiers={"email": "soft@example.com"}, password=PASSWORD
            )

        # Restore ann and verify authenticate works again
        await ann.restore()
        restored = await auth.authenticate("soft@example.com", PASSWORD)
        assert restored is not None
        assert restored.id == ann.id


# AUTH-27
async def test_aliased_and_excluded_user_fields_in_mongo_and_fastapi_me() -> (
    None
):
    async with init(AliasedUser, DataIdentifier, DataToken) as db:
        auth = Auth(
            user_model=AliasedUser,
            identifier_model=DataIdentifier,
            token_model=DataToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "alias@example.com"},
            password=PASSWORD,
            org_name="Acme",
            ephemeral_note="tmp",
        )
        raw = await db.database[AliasedUser.Settings.name].find_one(
            {"_id": user.id}
        )
        assert raw is not None
        assert raw["org_name"] == "Acme"
        assert "ephemeral_note" not in raw

        app = FastAPI()
        add_beanie_error_handlers(app)
        fa = FastAPIAuth(auth, public_fields=("org", "ephemeral_note"))
        app.include_router(fa.router(), prefix="/auth")

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://app.example.test",
        ) as client:
            await client.post(
                "/auth/login",
                json={
                    "identifier": "alias@example.com",
                    "password": PASSWORD,
                },
            )
            me = await client.get("/auth/me")
            assert me.status_code == 200
            body = me.json()
            assert body["org"] == "Acme"
            assert "ephemeral_note" not in body


# AUTH-28
async def test_builtin_and_custom_identifier_kinds_validation_and_422() -> (
    None
):
    def _validate_badge(value: str) -> None:
        if not value.startswith("B-") or not value[2:].isdigit():
            raise ValueError("badge must look like B-1234")

    class _PydanticBadge(BaseModel):
        code: int

    badge_kind = IdentifierKind(
        name="badge",
        normalize=lambda s: s.upper(),
        validate=_validate_badge,
    )
    async with init(BadgeMember, DataIdentifier, DataToken):
        auth = Auth(
            user_model=BadgeMember,
            identifier_model=DataIdentifier,
            token_model=DataToken,
            identifiers=[
                Identifiers.email(),
                Identifiers.username(min_length=3),
                Identifiers.phone(),
                badge_kind,
            ],
            hasher=PasswordHasher(scrypt_n=2**12),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={
                "email": "Mixed.Case@Example.COM",
                "username": "ann_dev",
                "phone": "+14155550199",
                "badge": "b-1234",
            },
            password=PASSWORD,
        )
        for login_id in (
            "mixed.case@example.com",
            "ann_dev",
            "+14155550199",
            "B-1234",
        ):
            authed = await auth.authenticate(login_id, PASSWORD)
            assert authed is not None
            assert authed.id == user.id

        for bad_ids in (
            {"email": "bad\u200b@example.com"},
            {"username": "ab"},
            {"phone": "123"},
            {"badge": "NOT-A-BADGE"},
        ):
            with pytest.raises(IdentifierError):
                await auth.register(identifiers=bad_ids, password=PASSWORD)

        # Pydantic ValidationError inside custom validator is not translated
        pydantic_kind = IdentifierKind(
            name="pcode",
            validate=lambda v: _PydanticBadge.model_validate({"code": v}),
        )
        with pytest.raises(ValidationError):
            pydantic_kind.prepare("not-an-int")

        # FastAPI /register returns HTTP 422 on invalid identifier
        app = FastAPI()
        add_beanie_error_handlers(app)
        fa = FastAPIAuth(auth)
        app.include_router(fa.router(register=True), prefix="/auth")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://app.example.test",
        ) as client:
            resp = await client.post(
                "/auth/register",
                json={
                    "identifiers": {"badge": "INVALID"},
                    "password": PASSWORD,
                },
            )
            assert resp.status_code == 422

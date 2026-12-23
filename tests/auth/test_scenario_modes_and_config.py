"""End-to-end public-API scenarios for Dimension 3 (modes, config, multi-pod, OAuth, rotation, RBAC)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import struct
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2
import pytest
from fastapi import FastAPI
from joserfc import jwt as jose_jwt

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    ADMINISTRATOR,
    MFA,
    AccessRefresh,
    Auth,
    Backend,
    Bearer,
    BearerTransport,
    CookieTransport,
    Factor,
    Hooks,
    Identifier,
    Identifiers,
    JWTConfig,
    JWTStrategy,
    LinkPolicy,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    RecoveryCode,
    RequestInfo,
    RevokedJWT,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SessionStrategy,
    SocialAccount,
    SocialSettings,
    StoredRole,
    Token,
    TokenLimit,
    TokenSettings,
    TokenStrategy,
    UsedLogoutToken,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import OIDC, Assurance, OAuthService
from beanie.exceptions import OAuthError, SecondFactorRequiredError
from beanie.fastapi import add_beanie_error_handlers
from beanie.platform.access import Prefix
from tests.support.auth_providers import DEFAULT_START, MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    serve_oidc,
)

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
BASE_URL = "https://app.example.test"
CALLBACK_FAKE = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
SECRET_OLD = "old-secret-material-at-least-32-bytes!"
SECRET_NEW = "new-secret-material-at-least-32-bytes!"
JWT_SECRET = "jwt-secret-material-at-least-32-bytes!"


class ModeMember(User):
    class Settings:
        name = "scenario_mode_members"


class ModeIdentifier(Identifier):
    class Settings:
        name = "scenario_mode_identifiers"
        indexes = Identifier.Settings.indexes


class ModeToken(Token):
    class Settings:
        name = "scenario_mode_tokens"
        indexes = Token.Settings.indexes


class ModeSocial(SocialAccount):
    class Settings:
        name = "scenario_mode_socials"
        indexes = SocialAccount.Settings.indexes


class ModeFactor(Factor):
    class Settings:
        name = "scenario_mode_factors"
        indexes = Factor.Settings.indexes


class ModeRecoveryCode(RecoveryCode):
    class Settings:
        name = "scenario_mode_recovery_codes"
        indexes = RecoveryCode.Settings.indexes


class ModeStoredRole(StoredRole):
    class Settings:
        name = "scenario_mode_roles"
        indexes = StoredRole.Settings.indexes


class ModeRevokedJWT(RevokedJWT):
    class Settings:
        name = "scenario_mode_revoked_jwts"
        indexes = RevokedJWT.Settings.indexes


class ModeUsedLogoutToken(UsedLogoutToken):
    class Settings:
        name = "scenario_mode_used_logout_tokens"
        indexes = UsedLogoutToken.Settings.indexes


class PostRight(StrEnum):
    READ = "post.read"
    UPDATE = "post.update"


@dataclass(frozen=True)
class OwnedPost:
    owner_id: Any


def _totp_code(secret_b32: str, now_ts: int) -> str:
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = now_ts // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def _logout_token(idp: LocalOIDC, **more: Any) -> str:
    now = int(time.time())
    body: dict[str, Any] = {
        "iss": ISSUER,
        "aud": idp.client_id,
        "iat": now,
        "exp": now + 120,
        "jti": "jti-1",
        "sub": "u-1",
        "sid": "s1",
        "events": {LOGOUT_EVENT: {}},
    }
    body.update(more)
    return jose_jwt.encode({"alg": "RS256", "kid": idp.kid}, body, idp.key)


# AUTH-34
async def test_cross_pod_stateless_oauth_login_and_session_verification(
    tmp_path: Path,
) -> None:
    async with (
        serve_oidc(tmp_path) as (idp, transport),
        init(ModeMember, ModeIdentifier, ModeToken, ModeSocial),
    ):

        def make_pod() -> FastAPI:
            provider = OIDC(
                "fake",
                discovery_url=DISCOVERY,
                client_id=idp.client_id,
                client_secret=idp.client_secret,
                transport=transport,
            )
            auth = Auth(
                user_model=ModeMember,
                identifier_model=ModeIdentifier,
                token_model=ModeToken,
                identifiers=[Identifiers.email()],
                hasher=PasswordHasher(scrypt_n=2**12),
                secrets=Secrets(current=SECRET_NEW),
                tokens=TokenSettings(policies={"web": Session()}),
                social=SocialSettings(
                    social_model=ModeSocial,
                    authenticators=[provider],
                    link_policy=LinkPolicy(create=True, link_by_email=True),
                ),
                mfa=MFARealm.disabled(),
            )
            app = FastAPI()
            add_beanie_error_handlers(app)
            fa = FastAPIAuth(auth)
            app.include_router(fa.router(), prefix="/auth")
            app.include_router(fa.oauth_router(base_url=BASE_URL))
            return app

        pod_a = make_pod()
        pod_b = make_pod()

        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=pod_a),
                base_url=BASE_URL,
                follow_redirects=False,
            ) as client_a,
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=pod_b),
                base_url=BASE_URL,
                follow_redirects=False,
            ) as client_b,
        ):
            # Step 1: begin on pod_a
            login_resp = await client_a.get(
                "/oauth/fake/login", params={"next": "/dashboard"}
            )
            assert login_resp.status_code == 303
            oauth_cookie = client_a.cookies.get("beanie_oauth")
            assert oauth_cookie is not None
            query = parse_qs(urlparse(login_resp.headers["location"]).query)

            # Step 2: authorize at OIDC provider
            code = idp.authorize(
                redirect_uri=CALLBACK_FAKE,
                nonce=query["nonce"][0],
                code_challenge=query["code_challenge"][0],
            )

            # Step 3: callback hits pod_b with pod_a's beanie_oauth cookie
            client_b.cookies.set("beanie_oauth", oauth_cookie)
            cb_resp = await client_b.get(
                "/oauth/fake/callback",
                params={"code": code, "state": query["state"][0]},
            )
            assert cb_resp.status_code == 303
            assert cb_resp.headers["location"] == "/dashboard"
            session_cookie = client_b.cookies.get("beanie_session")
            assert session_cookie is not None

            # Step 4: pod_a immediately authenticates session issued by pod_b
            client_a.cookies.set("beanie_session", session_cookie)
            me_resp = await client_a.get("/auth/me")
            assert me_resp.status_code == 200
            assert me_resp.json()["is_active"] is True


# AUTH-38
async def test_custom_token_prefix_sync_async_rules_and_restricted_router_policy() -> (
    None
):
    def sync_owner_rule(user: ModeMember, obj: Any) -> bool:
        return isinstance(obj, OwnedPost) and obj.owner_id == user.id

    async def async_owner_rule(user: ModeMember, obj: Any) -> bool:
        await asyncio.sleep(0)
        return isinstance(obj, OwnedPost) and obj.owner_id == user.id

    async with init(ModeMember, ModeIdentifier, ModeToken):
        auth_sync = Auth(
            user_model=ModeMember,
            identifier_model=ModeIdentifier,
            token_model=ModeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            tokens=TokenSettings(
                prefixes={"api": "myapp_"},
                policies={
                    "web": Session(),
                    "api": Bearer(ttl=None),
                    "mobile": AccessRefresh(),
                },
            ),
            right_types=[PostRight],
            rights=RightsSettings(
                roles=[
                    Role(
                        name="writer",
                        rights={PostRight.READ, PostRight.UPDATE},
                    )
                ],
                rules={PostRight.UPDATE: sync_owner_rule},
            ),
            mfa=MFARealm.disabled(),
        )
        auth_async = Auth(
            user_model=ModeMember,
            identifier_model=ModeIdentifier,
            token_model=ModeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            right_types=[PostRight],
            rights=RightsSettings(
                roles=[
                    Role(
                        name="writer",
                        rights={PostRight.READ, PostRight.UPDATE},
                    )
                ],
                rules={PostRight.UPDATE: async_owner_rule},
            ),
            mfa=MFARealm.disabled(),
        )

        ann = await auth_sync.register(
            identifiers={"email": "writer@example.com"},
            password=PASSWORD,
            roles=["writer"],
        )
        bob = await auth_sync.register(
            identifiers={"email": "other@example.com"},
            password=PASSWORD,
        )

        # Step 1: API token with custom prefix and narrowed rights/collections
        token_str = await auth_sync.create_token(
            ann,
            mode=Mode.READ_ONLY,
            rights={PostRight.READ},
            collections=[Prefix("Order")],
        )
        assert token_str.startswith("myapp_")
        identified = await auth_sync.identify(
            RequestInfo(headers={"authorization": f"Bearer {token_str}"})
        )
        assert identified.principal is not None
        assert auth_sync.can(identified.principal, PostRight.READ) is True
        assert auth_sync.can(identified.principal, PostRight.UPDATE) is False

        # Step 2: sync & async object rules narrow (never widen)
        ann_post = OwnedPost(owner_id=ann.id)
        bob_post = OwnedPost(owner_id=bob.id)
        assert auth_sync.can(ann, PostRight.UPDATE, ann_post) is True
        assert auth_sync.can(ann, PostRight.UPDATE, bob_post) is False
        assert auth_sync.can(bob, PostRight.UPDATE, bob_post) is False
        assert await auth_async.acan(ann, PostRight.UPDATE, ann_post) is True
        assert await auth_async.acan(ann, PostRight.UPDATE, bob_post) is False
        assert await auth_async.acan(bob, PostRight.UPDATE, bob_post) is False

        # Step 3: router restricted to policies=["web"] refuses ?policy=mobile
        app = FastAPI()
        add_beanie_error_handlers(app)
        fa = FastAPIAuth(auth_sync)
        app.include_router(fa.router(policies=["web"]), prefix="/auth")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=BASE_URL,
        ) as client:
            resp = await client.post(
                "/auth/login?policy=mobile",
                json={
                    "identifier": "writer@example.com",
                    "password": PASSWORD,
                },
            )
            assert resp.status_code == 400
            assert resp.json()["detail"]["code"] == "unknown_policy"


# AUTH-39
async def test_hooks_on_login_failure_leaves_zero_tokens_and_shared_ip_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registered: list[Any] = []
    logged_in: list[Any] = []
    fail_next = False

    async def on_registered(user: ModeMember) -> None:
        await asyncio.sleep(0)
        registered.append(user.id)

    async def on_login(user: ModeMember) -> None:
        await asyncio.sleep(0)
        if fail_next:
            raise RuntimeError("audit down")
        logged_in.append(user.id)

    async with init(ModeMember, ModeIdentifier, ModeToken):
        auth = Auth(
            user_model=ModeMember,
            identifier_model=ModeIdentifier,
            token_model=ModeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            hooks=Hooks(on_registered=on_registered, on_login=on_login),
            mfa=MFARealm.disabled(),
        )

        # Step 1: register fires on_registered
        ann = await auth.register(
            identifiers={"email": "hook@example.com"}, password=PASSWORD
        )
        assert registered == [ann.id]

        # Step 2: clean login fires on_login
        first = await auth.login(ann, policy="web")
        assert logged_in == [ann.id]
        assert len(await auth.tokens(ann)) == 1
        assert await ModeToken.count() == 1

        # Step 3: failing on_login propagates and leaves 0 newly active tokens
        fail_next = True
        with pytest.raises(RuntimeError, match="audit down"):
            await auth.login(ann, policy="web")
        assert len(await auth.tokens(ann)) == 1
        assert await ModeToken.find({"revoked_at": None}).count() == 1
        assert await auth.lookup(first.token) is not None

        # Step 4: 5 distinct users logging in from one IP logs proxy warning once
        fail_next = False
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="beanie.auth"):
            for idx in range(5):
                await auth.register(
                    identifiers={"email": f"peer{idx}@example.com"},
                    password=PASSWORD,
                )
                authed = await auth.authenticate(
                    f"peer{idx}@example.com",
                    PASSWORD,
                    address="203.0.113.9",
                )
                assert authed is not None

        proxy_warnings = [
            rec.getMessage()
            for rec in caplog.records
            if "--proxy-headers" in rec.getMessage()
            and "--forwarded-allow-ips" in rec.getMessage()
        ]
        assert len(proxy_warnings) == 1


# AUTH-40
async def test_per_provider_link_by_email_and_assurance_two_factor_enforcement(
    tmp_path: Path,
) -> None:
    async with (
        serve_oidc(tmp_path) as (idp, transport),
        init(ModeMember, ModeIdentifier, ModeToken, ModeSocial),
    ):
        now_dt = datetime.now(UTC)
        corp = OIDC(
            "corp",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=transport,
            link_by_email=True,
            assurance=Assurance(factors=2, max_age=timedelta(minutes=15)),
        )
        partner = OIDC(
            "partner",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=transport,
            link_by_email=False,
        )
        auth = Auth(
            user_model=ModeMember,
            identifier_model=ModeIdentifier,
            token_model=ModeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            secrets=Secrets(current=SECRET_NEW),
            social=SocialSettings(
                social_model=ModeSocial,
                authenticators=[corp, partner],
                link_policy=LinkPolicy(create=True, link_by_email=False),
            ),
            mfa=MFARealm.disabled(),
        )
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        ident = await ModeIdentifier.find_one({"user_id": ann.id})
        assert ident is not None
        await ident.set({ModeIdentifier.verified_at: now_dt})

        service = OAuthService(auth, base_url=BASE_URL)

        async def finish_flow(
            provider_name: str,
            *,
            sub: str,
            email: str,
            extra: dict[str, Any] | None = None,
        ) -> Any:
            begun = await service.begin(provider_name)
            q = parse_qs(urlparse(begun.url).query)
            cb = f"{BASE_URL}/oauth/{provider_name}/callback"
            code = idp.authorize(
                redirect_uri=cb,
                nonce=q["nonce"][0],
                code_challenge=q["code_challenge"][0],
                sub=sub,
                email=email,
                email_verified=True,
                extra=extra or {},
            )
            return await service.finish(
                provider_name,
                {"code": code, "state": q["state"][0]},
                begun.cookie,
            )

        # Step 1: corporate provider with 2 factors + recent auth_time auto-links
        recent_ts = int(time.time()) - 60
        done = await finish_flow(
            "corp",
            sub="corp-ann-1",
            email="ann@example.com",
            extra={"amr": ["pwd", "otp"], "auth_time": recent_ts},
        )
        assert done.user.id == ann.id
        assert await ModeMember.count() == 1

        # Step 2a: 1 factor kind (pwd + pin are both knowledge) -> refused
        with pytest.raises(OAuthError) as single_factor_err:
            await finish_flow(
                "corp",
                sub="corp-ann-1",
                email="ann@example.com",
                extra={"amr": ["pwd", "pin"], "auth_time": recent_ts},
            )
        assert single_factor_err.value.beanie_code == "access_denied"

        # Step 2b: stale auth_time (> 15m) -> refused
        stale_ts = int(time.time()) - 1800
        with pytest.raises(OAuthError) as stale_err:
            await finish_flow(
                "corp",
                sub="corp-ann-1",
                email="ann@example.com",
                extra={"amr": ["pwd", "otp"], "auth_time": stale_ts},
            )
        assert stale_err.value.beanie_code == "access_denied"

        # Step 3: partner OIDC with link_by_email=False does NOT link to ann
        partner_done = await finish_flow(
            "partner",
            sub="partner-sub-99",
            email="ann@example.com",
        )
        assert partner_done.user.id != ann.id
        assert await ModeMember.count() == 2


# AUTH-41
async def test_backchannel_logout_revokes_sid_jwt_family_and_rejects_jti_replay(
    tmp_path: Path,
) -> None:
    async with serve_oidc(tmp_path) as (idp, transport):
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=transport,
        )
        auth = Auth(
            user_model=ModeMember,
            identifier_model=ModeIdentifier,
            token_model=ModeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            secrets=Secrets(current=SECRET_NEW),
            tokens=TokenSettings(
                jwt=JWTConfig(
                    secret=JWT_SECRET,
                    issuer="https://app.example.test",
                    audience="api",
                ),
                jwt_revoked_model=ModeRevokedJWT,
                policies={
                    "web": Session(),
                    "mobile": AccessRefresh(access_format="jwt"),
                },
                backends=[
                    Backend(
                        CookieTransport("beanie_session"),
                        SessionStrategy(),
                    ),
                    Backend(BearerTransport(), JWTStrategy()),
                ],
            ),
            social=SocialSettings(
                social_model=ModeSocial,
                logout_jti_model=ModeUsedLogoutToken,
                authenticators=[provider],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
            mfa=MFARealm.disabled(),
        )
        async with init(*auth.models):
            service = OAuthService(auth, base_url=BASE_URL)

            async def oidc_mobile_login(sid: str) -> Any:
                begun = await service.begin("fake", policy="mobile")
                q = parse_qs(urlparse(begun.url).query)
                code = idp.authorize(
                    redirect_uri=CALLBACK_FAKE,
                    nonce=q["nonce"][0],
                    code_challenge=q["code_challenge"][0],
                    sub="u-1",
                    email="u1@example.com",
                    extra={"sid": sid},
                )
                return await service.finish(
                    "fake",
                    {"code": code, "state": q["state"][0]},
                    begun.cookie,
                )

            # Step 1: sign in twice (s1 and s2), refresh s1 once -> multiple s1 JWTs
            s1_first = await oidc_mobile_login("s1")
            assert s1_first.issued is not None
            assert s1_first.issued.refresh_token is not None
            s1_second = await auth.refresh(s1_first.issued.refresh_token)
            assert s1_second is not None
            assert s1_second.refresh_token is not None

            s2_first = await oidc_mobile_login("s2")
            assert s2_first.issued is not None

            app = FastAPI()
            add_beanie_error_handlers(app)
            app.include_router(
                FastAPIAuth(auth).oauth_router(
                    base_url=BASE_URL, policies=("web", "mobile")
                )
            )
            form_hdr = {"content-type": "application/x-www-form-urlencoded"}
            tok = _logout_token(idp, sub="u-1", sid="s1", jti="jti-s1-once")

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=BASE_URL,
            ) as client:
                # Step 2: valid back-channel logout for sid="s1"
                resp = await client.post(
                    "/oauth/fake/backchannel-logout",
                    content=urlencode({"logout_token": tok}),
                    headers=form_hdr,
                )
                assert resp.status_code == 200

                # Step 3: replaying same jti returns 400 invalid_request
                replay = await client.post(
                    "/oauth/fake/backchannel-logout",
                    content=urlencode({"logout_token": tok}),
                    headers=form_hdr,
                )
                assert replay.status_code == 400
                assert replay.json() == {"error": "invalid_request"}

            # Step 4: all s1 JWTs and refresh token revoked, s2 still valid
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={
                            "authorization": f"Bearer {s1_first.issued.token}"
                        }
                    )
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {s1_second.token}"}
                    )
                )
            ).principal is None
            assert await auth.refresh(s1_second.refresh_token) is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={
                            "authorization": f"Bearer {s2_first.issued.token}"
                        }
                    )
                )
            ).principal is not None


# AUTH-42
async def test_zero_downtime_secrets_rotation_across_links_cookies_mfa_and_totp(
    tmp_path: Path,
) -> None:
    async with (
        serve_oidc(tmp_path) as (idp, transport),
        init(
            ModeMember,
            ModeIdentifier,
            ModeToken,
            ModeSocial,
            ModeFactor,
            ModeRecoveryCode,
        ),
    ):
        clock = MovableClock(DEFAULT_START.replace(second=5))

        def make_stack(
            secrets: Secrets,
        ) -> tuple[
            Auth[ModeMember],
            MFA[ModeMember],
            OAuthService[ModeMember],
            list[str],
            list[str],
        ]:
            resets: list[str] = []
            verifies: list[str] = []
            provider = OIDC(
                "fake",
                discovery_url=DISCOVERY,
                client_id=idp.client_id,
                client_secret=idp.client_secret,
                transport=transport,
            )
            auth = Auth(
                user_model=ModeMember,
                identifier_model=ModeIdentifier,
                token_model=ModeToken,
                identifiers=[Identifiers.email()],
                hasher=PasswordHasher(scrypt_n=2**12),
                clock=clock,
                secrets=secrets,
                links=LinkSettings(
                    on_reset_requested=lambda u, link: resets.append(link),
                    on_verify_requested=lambda u, ident, link: verifies.append(
                        link
                    ),
                ),
                social=SocialSettings(
                    social_model=ModeSocial,
                    authenticators=[provider],
                    link_policy=LinkPolicy(create=True, link_by_email=True),
                ),
                mfa=MFARealm.required(factor_model=ModeFactor),
            )
            mfa: MFA[ModeMember] = MFA(
                auth,
                issuer="Acme",
                recovery_model=ModeRecoveryCode,
            )
            oauth_svc = OAuthService(auth, base_url=BASE_URL)
            return auth, mfa, oauth_svc, resets, verifies

        # Phase 1: OLD secret only
        auth_old, mfa_old, oauth_old, resets_old, verifies_old = make_stack(
            Secrets(current=SECRET_OLD)
        )
        ann = await auth_old.register(
            identifiers={"email": "rot@example.com"}, password=PASSWORD
        )
        await auth_old.request_reset("rot@example.com")
        await auth_old.request_verification(ann, "email")
        reset_link_old = resets_old[0]
        verify_link_old = verifies_old[0]

        enrollment = await mfa_old.begin_totp(ann, password=PASSWORD)
        await mfa_old.confirm_totp(
            ann, _totp_code(enrollment.secret, int(clock.now.timestamp()))
        )
        factor_before = await ModeFactor.find_one({"user_id": ann.id})
        assert factor_before is not None
        old_sealed_prefix = factor_before.sealed.split(":", 2)[:2]

        with pytest.raises(SecondFactorRequiredError) as caught:
            await auth_old.login(ann, policy="web")
        pending_old = caught.value.pending

        begun_old = await oauth_old.begin("fake")
        begun_old_unused = await oauth_old.begin("fake")
        q_old = parse_qs(urlparse(begun_old.url).query)
        code_old = idp.authorize(
            redirect_uri=CALLBACK_FAKE,
            nonce=q_old["nonce"][0],
            code_challenge=q_old["code_challenge"][0],
            sub="rot-sub-1",
            email="rot-oauth@example.com",
        )

        # Phase 2: Overlap Secrets(current=NEW, previous=(OLD,))
        auth_mid, mfa_mid, oauth_mid, _, _ = make_stack(
            Secrets(current=SECRET_NEW, previous=(SECRET_OLD,))
        )
        assert await auth_mid.verify_identifier(verify_link_old) is not None
        assert (
            await oauth_mid.finish(
                "fake",
                {"code": code_old, "state": q_old["state"][0]},
                begun_old.cookie,
            )
        ).issued is not None

        clock.advance(seconds=30)
        totp_code_mid = _totp_code(
            enrollment.secret, int(clock.now.timestamp())
        )
        finished_mfa = await mfa_mid.finish(pending_old, totp_code_mid)
        assert finished_mfa is not None

        # Factor.sealed was transparently re-sealed with NEW's key ID
        factor_after = await ModeFactor.find_one({"user_id": ann.id})
        assert factor_after is not None
        new_sealed_prefix = factor_after.sealed.split(":", 2)[:2]
        assert new_sealed_prefix != old_sealed_prefix

        # Issue one more OLD reset link before dropping OLD, and verify overlap reset
        reset_after_mid = await auth_mid.reset_password(
            reset_link_old, "a rotated long password"
        )
        assert reset_after_mid is not None

        # Phase 3: Drop OLD -> Secrets(current=NEW)
        auth_new, mfa_new, oauth_new, _, _ = make_stack(
            Secrets(current=SECRET_NEW)
        )
        clock.advance(seconds=30)
        totp_code_new = _totp_code(
            enrollment.secret, int(clock.now.timestamp())
        )
        assert await mfa_new.verify(reset_after_mid, totp_code_new) is True

        # Unrotated OLD artifacts fail closed cleanly
        assert await auth_new.verify_identifier(verify_link_old) is None
        assert await mfa_new.finish(pending_old, totp_code_new) is None
        q_unused = parse_qs(urlparse(begun_old_unused.url).query)
        code_unused = idp.authorize(
            redirect_uri=CALLBACK_FAKE,
            nonce=q_unused["nonce"][0],
            code_challenge=q_unused["code_challenge"][0],
            sub="rot-sub-2",
            email="rot2@example.com",
        )
        with pytest.raises(OAuthError):
            await oauth_new.finish(
                "fake",
                {"code": code_unused, "state": q_unused["state"][0]},
                begun_old_unused.cookie,
            )


# AUTH-43
async def test_role_removal_revokes_jwt_immediately_and_narrowed_admin_token() -> (
    None
):
    async with init(ModeMember, ModeIdentifier, ModeToken, ModeStoredRole):
        clock = MovableClock(DEFAULT_START)
        auth = Auth(
            user_model=ModeMember,
            identifier_model=ModeIdentifier,
            token_model=ModeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            clock=clock,
            rights=RightsSettings(role_model=ModeStoredRole),
            tokens=TokenSettings(
                jwt=JWTConfig(
                    secret=JWT_SECRET,
                    issuer="https://app.example.test",
                    audience="api",
                ),
                policies={
                    "web": Session(),
                    "mobile": AccessRefresh(access_format="jwt"),
                    "api": Bearer(ttl=None),
                },
                backends=[
                    Backend(
                        CookieTransport("beanie_session"),
                        SessionStrategy(),
                    ),
                    Backend(BearerTransport(), JWTStrategy()),
                    Backend(BearerTransport(), TokenStrategy()),
                ],
            ),
            mfa=MFARealm.disabled(),
        )
        await auth.create_role(
            Role(name="editor", rights={Right.READ, Right.EDIT})
        )

        ann = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["editor"],
        )
        ann_sess = await auth.login(ann, policy="web")
        ann_jwt = await auth.login(ann, policy="mobile")

        # Confirm EDIT works on both session and JWT before role removal
        p_sess_before = (
            await auth.identify(
                RequestInfo(cookies={"beanie_session": ann_sess.token})
            )
        ).principal
        p_jwt_before = (
            await auth.identify(
                RequestInfo(
                    headers={"authorization": f"Bearer {ann_jwt.token}"}
                )
            )
        ).principal
        assert p_sess_before is not None
        assert p_jwt_before is not None
        assert auth.can(p_sess_before, Right.EDIT) is True
        assert auth.can(p_jwt_before, Right.EDIT) is True

        # Step 1: remove "editor" from ann.roles -> immediately revokes on both session & JWT
        await ann.set({ModeMember.roles: []})
        p_sess_after = (
            await auth.identify(
                RequestInfo(cookies={"beanie_session": ann_sess.token})
            )
        ).principal
        p_jwt_after = (
            await auth.identify(
                RequestInfo(
                    headers={"authorization": f"Bearer {ann_jwt.token}"}
                )
            )
        ).principal
        assert p_sess_after is not None
        assert p_jwt_after is not None
        assert auth.can(p_sess_after, Right.EDIT) is False
        assert auth.can(p_jwt_after, Right.EDIT) is False

        # Step 2: ADMINISTRATOR with narrowed API token
        root = await auth.register(
            identifiers={"email": "root@example.com"},
            password=PASSWORD,
            roles=[ADMINISTRATOR.name],
        )
        assert auth.is_administrator(root) is True
        narrowed = await auth.login(
            root,
            policy="api",
            limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
        )
        p_root = (
            await auth.identify(
                RequestInfo(
                    headers={"authorization": f"Bearer {narrowed.token}"}
                )
            )
        ).principal
        assert p_root is not None
        assert auth.can(p_root, Right.READ) is True
        assert auth.can(p_root, Right.DELETE) is False
        assert auth.is_administrator(p_root) is False

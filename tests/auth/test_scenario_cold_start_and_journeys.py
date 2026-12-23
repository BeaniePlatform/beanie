"""End-to-end public-API scenarios for Dimension 1 (cold start and primary auth journeys)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest
from click.testing import CliRunner
from fastapi import FastAPI

from beanie.auth import (
    MFA,
    AccessRefresh,
    Auth,
    Backend,
    Bearer,
    BearerTransport,
    Factor,
    Identifier,
    Identifiers,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    MongoThrottle,
    PasswordHasher,
    RecoveryCode,
    RequestInfo,
    Secrets,
    Session,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.keys import KeyRing, SigningKey
from beanie.executors.cli import cli
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import DEFAULT_START, MovableClock
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
SECRET = "a secret of at least 32 bytes, ok!"


class JourneyMember(User):
    class Settings:
        name = "scenario_journey_members"


class JourneyIdentifier(Identifier):
    class Settings:
        name = "scenario_journey_identifiers"
        indexes = Identifier.Settings.indexes


class JourneyToken(Token):
    class Settings:
        name = "scenario_journey_tokens"
        indexes = Token.Settings.indexes


class JourneyFactor(Factor):
    class Settings:
        name = "scenario_journey_factors"
        indexes = Factor.Settings.indexes


class JourneyRecoveryCode(RecoveryCode):
    class Settings:
        name = "scenario_journey_recovery_codes"
        indexes = RecoveryCode.Settings.indexes


def _totp_code(secret_b32: str, now_ts: int) -> str:
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = now_ts // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


# AUTH-02
async def test_cold_start_bare_user_fastapi_register_login_me_logout() -> None:
    async with scratch_database("auth_cold_start") as database:
        throttle = MongoThrottle(database)
        auth = Auth(
            user_model=User,
            throttle=throttle,
            mfa=MFARealm.disabled(),
        )
        await init_on(database, *auth.models)
        app = FastAPI()
        add_beanie_error_handlers(app)
        fa = FastAPIAuth(auth)
        app.include_router(fa.router(register=True), prefix="/auth")

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://app.example.test",
        ) as client:
            reg = await client.post(
                "/auth/register",
                json={
                    "identifiers": {"email": "new@example.com"},
                    "password": "a long password",
                },
            )
            assert reg.status_code == 202
            assert reg.json() == {"status": "received"}

            id_indexes = await database["auth_identifiers"].index_information()
            tok_indexes = await database["auth_tokens"].index_information()
            assert any(
                info.get("unique") is True for info in id_indexes.values()
            )
            assert any(
                info.get("unique") is True for info in tok_indexes.values()
            )

            login = await client.post(
                "/auth/login",
                json={
                    "identifier": "new@example.com",
                    "password": "a long password",
                },
            )
            assert login.status_code == 204
            set_cookies = login.headers.get_list("set-cookie")
            session_cookie_hdr = next(
                c for c in set_cookies if c.startswith("beanie_session=")
            )
            assert "HttpOnly" in session_cookie_hdr
            assert "Secure" in session_cookie_hdr
            assert "samesite=lax" in session_cookie_hdr.lower()
            assert any(c.startswith("beanie_csrf=") for c in set_cookies)

            me = await client.get("/auth/me")
            assert me.status_code == 200
            body = me.json()
            assert body["id"]
            assert body["is_active"] is True
            assert body["roles"] == []
            assert "password_hash" not in body

            csrf_value = client.cookies.get("beanie_csrf")
            assert csrf_value is not None
            logout = await client.post(
                "/auth/logout",
                headers={
                    "X-CSRF-Token": csrf_value,
                    "Origin": "https://app.example.test",
                },
            )
            assert logout.status_code == 204
            logout_cookies = logout.headers.get_list("set-cookie")
            assert any(
                c.startswith("beanie_session=") and "Max-Age=0" in c
                for c in logout_cookies
            )
            assert any(
                c.startswith("beanie_csrf=") and "Max-Age=0" in c
                for c in logout_cookies
            )

            me_after = await client.get("/auth/me")
            assert me_after.status_code == 401


# AUTH-03
async def test_legacy_password_rehash_and_set_password_keep_and_revoke_all() -> (
    None
):
    async with init(JourneyMember, JourneyIdentifier, JourneyToken):
        clock = MovableClock(DEFAULT_START)
        auth = Auth(
            user_model=JourneyMember,
            identifier_model=JourneyIdentifier,
            token_model=JourneyToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            clock=clock,
            tokens=TokenSettings(
                policies={
                    "web": Session(),
                    "script": Bearer(ttl=None),
                }
            ),
            mfa=MFARealm.disabled(),
        )
        salt = "legacysalt"
        rounds = 100_000
        raw = hashlib.pbkdf2_hmac(
            "sha256", PASSWORD.encode(), salt.encode(), rounds
        )
        django_hash = (
            f"pbkdf2_sha256${rounds}${salt}${base64.b64encode(raw).decode()}"
        )

        user = await auth.register(
            identifiers={"email": "legacy@example.com"},
            password="temp long password",
        )
        await user.set({JourneyMember.password_hash: django_hash})

        dev1 = await auth.login(user, policy="web")
        dev2 = await auth.login(user, policy="web")
        api_tok = await auth.login(user, policy="script")

        # Step 1: authenticate transparently rehashes legacy Django PBKDF2 to scrypt
        authed = await auth.authenticate("legacy@example.com", PASSWORD)
        assert authed is not None
        reloaded = await JourneyMember.get(user.id)
        assert reloaded is not None
        assert reloaded.password_hash is not None
        assert reloaded.password_hash.reveal().startswith("beanie_scrypt$")

        # Step 2: set_password with keep=dev1.token keeps dev1 + API, revokes dev2
        clock.advance(seconds=10)
        await auth.set_password(
            reloaded, "a brand new long password", keep=dev1.token
        )
        after_first = await JourneyMember.get(user.id)
        assert after_first is not None
        assert after_first.tokens_valid_after is not None
        assert await auth.lookup(dev1.token) is not None
        assert await auth.lookup(dev2.token) is None
        assert await auth.lookup(api_tok.token) is not None

        # Step 3: set_password revoking all token kinds ends remaining sessions & API
        clock.advance(seconds=10)
        await auth.set_password(
            after_first,
            "another brand new long password",
            revoke=("session", "access", "refresh", "api"),
        )
        assert await auth.lookup(dev1.token) is None
        assert await auth.lookup(api_tok.token) is None


# AUTH-06
async def test_cli_keys_new_keyring_rotation_and_jwks_route(
    tmp_path: Path,
) -> None:
    k1_path = tmp_path / "k1.pem"
    k2_path = tmp_path / "k2.pem"
    runner = CliRunner()
    res1 = runner.invoke(
        cli,
        [
            "auth",
            "keys",
            "new",
            "--alg",
            "ES256",
            "--kid",
            "k1",
            "--out",
            str(k1_path),
        ],
    )
    res2 = runner.invoke(
        cli,
        [
            "auth",
            "keys",
            "new",
            "--alg",
            "ES256",
            "--kid",
            "k2",
            "--out",
            str(k2_path),
        ],
    )
    assert res1.exit_code == 0, res1.output
    assert res2.exit_code == 0, res2.output
    if os.name != "nt":
        assert (k1_path.stat().st_mode & 0o777) == 0o600
        assert (k2_path.stat().st_mode & 0o777) == 0o600

    k1 = SigningKey.from_pem(k1_path.read_text(), kid="k1")
    k1_verify = SigningKey.from_pem(k1_path.read_text(), kid="k1", sign=False)
    k2 = SigningKey.from_pem(k2_path.read_text(), kid="k2")

    async with init(JourneyMember, JourneyIdentifier, JourneyToken):
        clock = MovableClock(DEFAULT_START)

        def make_jwt_auth(ring: KeyRing) -> Auth[JourneyMember]:
            return Auth(
                user_model=JourneyMember,
                identifier_model=JourneyIdentifier,
                token_model=JourneyToken,
                identifiers=[Identifiers.email()],
                hasher=PasswordHasher(scrypt_n=2**12),
                clock=clock,
                tokens=TokenSettings(
                    jwt=JWTConfig(
                        keys=ring,
                        issuer="https://auth.example.test",
                        audience="api.example.test",
                    ),
                    policies={"mobile": AccessRefresh(access_format="jwt")},
                    backends=[Backend(BearerTransport(), JWTStrategy())],
                ),
                mfa=MFARealm.disabled(),
            )

        auth1 = make_jwt_auth(KeyRing(k1))
        user = await auth1.register(
            identifiers={"email": "rot@example.com"}, password=PASSWORD
        )
        jwt1 = (await auth1.login(user, policy="mobile")).token

        # Overlap phase: sign with k2, verify both k1 and k2, publish both public keys
        auth2 = make_jwt_auth(KeyRing(k2, k1_verify))
        jwt2 = (await auth2.login(user, policy="mobile")).token

        id1 = await auth2.identify(
            RequestInfo(headers={"authorization": f"Bearer {jwt1}"})
        )
        id2 = await auth2.identify(
            RequestInfo(headers={"authorization": f"Bearer {jwt2}"})
        )
        assert id1.principal is not None
        assert id1.principal.user.id == user.id
        assert id2.principal is not None
        assert id2.principal.user.id == user.id

        app = FastAPI()
        fa2 = FastAPIAuth(auth2)
        app.include_router(fa2.jwks_router())
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://auth.example.test",
        ) as client:
            jwks_resp = await client.get("/.well-known/jwks.json")
            assert jwks_resp.status_code == 200
            keys = jwks_resp.json()["keys"]
            assert {k["kid"] for k in keys} == {"k1", "k2"}
            for key_obj in keys:
                assert "d" not in key_obj

        # Retire k1: only k2 verifies
        auth3 = make_jwt_auth(KeyRing(k2))
        retired = await auth3.identify(
            RequestInfo(headers={"authorization": f"Bearer {jwt1}"})
        )
        active = await auth3.identify(
            RequestInfo(headers={"authorization": f"Bearer {jwt2}"})
        )
        assert retired.principal is None
        assert active.principal is not None
        assert active.principal.user.id == user.id


# AUTH-10
async def test_fastapi_mfa_totp_and_single_use_recovery_code_login() -> None:
    async with init(
        JourneyMember,
        JourneyIdentifier,
        JourneyToken,
        JourneyFactor,
        JourneyRecoveryCode,
    ):
        clock = MovableClock(DEFAULT_START.replace(second=5))
        auth = Auth(
            user_model=JourneyMember,
            identifier_model=JourneyIdentifier,
            token_model=JourneyToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            clock=clock,
            secrets=Secrets(current=SECRET),
            mfa=MFARealm.required(factor_model=JourneyFactor),
        )
        mfa: MFA[JourneyMember] = MFA(
            auth,
            issuer="Acme",
            recovery_model=JourneyRecoveryCode,
        )
        user = await auth.register(
            identifiers={"email": "mfa@example.com"}, password=PASSWORD
        )
        enrollment = await mfa.begin_totp(user, password=PASSWORD)
        recovery_codes = await mfa.confirm_totp(
            user, _totp_code(enrollment.secret, int(clock.now.timestamp()))
        )
        assert len(recovery_codes) == 10

        app = FastAPI()
        add_beanie_error_handlers(app)
        fa = FastAPIAuth(auth)
        app.include_router(fa.router(), prefix="/auth")

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://app.example.test",
        ) as client:
            step1 = await client.post(
                "/auth/login",
                json={"identifier": "mfa@example.com", "password": PASSWORD},
            )
            assert step1.status_code == 403
            body = step1.json()
            assert body["error"] == "mfa_required"
            assert body["pending"]
            assert "set-cookie" not in step1.headers

            clock.advance(seconds=30)
            totp_res = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": body["pending"],
                    "code": _totp_code(
                        enrollment.secret, int(clock.now.timestamp())
                    ),
                },
            )
            assert totp_res.status_code == 204
            cookies = totp_res.headers.get_list("set-cookie")
            assert any(c.startswith("beanie_session=") for c in cookies)
            assert any(c.startswith("beanie_csrf=") for c in cookies)

            # Repeat login using a single-use recovery code
            step2 = await client.post(
                "/auth/login",
                json={"identifier": "mfa@example.com", "password": PASSWORD},
            )
            assert step2.status_code == 403
            rec_ok = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": step2.json()["pending"],
                    "code": recovery_codes[0],
                },
            )
            assert rec_ok.status_code == 204

            # Reusing the same recovery code fails with 401 bad_second_step
            step3 = await client.post(
                "/auth/login",
                json={"identifier": "mfa@example.com", "password": PASSWORD},
            )
            assert step3.status_code == 403
            rec_replay = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": step3.json()["pending"],
                    "code": recovery_codes[0],
                },
            )
            assert rec_replay.status_code == 401
            assert rec_replay.json()["detail"]["code"] == "bad_second_step"


# AUTH-16
async def test_session_sliding_idle_and_hard_absolute_lifetime() -> None:
    async with init(JourneyMember, JourneyIdentifier, JourneyToken):
        clock = MovableClock(DEFAULT_START)
        auth = Auth(
            user_model=JourneyMember,
            identifier_model=JourneyIdentifier,
            token_model=JourneyToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            clock=clock,
            tokens=TokenSettings(
                policies={
                    "web": Session(
                        idle=timedelta(hours=2),
                        absolute=timedelta(hours=24),
                    )
                }
            ),
            mfa=MFARealm.disabled(),
        )
        ann = await auth.register(
            identifiers={"email": "slide@example.com"}, password=PASSWORD
        )
        active_sess = await auth.login(ann, policy="web")
        idle_sess = await auth.login(ann, policy="web")

        # Slide active_sess every 90m for 22.5h (15 steps)
        for step in range(15):
            clock.advance(minutes=90)
            active_id = await auth.identify(
                RequestInfo(cookies={"beanie_session": active_sess.token})
            )
            assert active_id.principal is not None
            if step == 1:
                # 3h elapsed (> 2h idle) with no requests on idle_sess -> expired
                idle_id = await auth.identify(
                    RequestInfo(cookies={"beanie_session": idle_sess.token})
                )
                assert idle_id.principal is None

        # Advance past 24h+1m (22.5h + 91m = 24h01m): active_sess hits absolute limit
        clock.advance(minutes=91)
        expired_active = await auth.identify(
            RequestInfo(cookies={"beanie_session": active_sess.token})
        )
        assert expired_active.principal is None

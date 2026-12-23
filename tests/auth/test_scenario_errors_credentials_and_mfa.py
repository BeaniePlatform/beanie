"""End-to-end public-API scenarios for Dimension 4 (Part 1): disabled users,
IdentifyReason precedence, crafted JWT/ALB attacks, MFA gates, refresh retry,
external JWKS/OIDC outage recovery, and password reset edge recovery."""

import asyncio
import base64
import hashlib
import hmac
import json
import struct
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import cbor2
import httpx2
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import Depends, FastAPI
from joserfc.jwk import RSAKey

from beanie.actions import Insert, after_event
from beanie.auth import (
    MFA,
    AccessRefresh,
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Bearer,
    BearerTransport,
    CookieTransport,
    Factor,
    HeaderTransport,
    Identifier,
    Identifiers,
    IdentifyReason,
    JWTConfig,
    JWTStrategy,
    LinkSettings,
    LoginThrottle,
    MFARealm,
    PasskeyChallenge,
    PasskeyCredential,
    PasskeySettings,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RefreshRetry,
    RequestInfo,
    Secrets,
    Session,
    SessionStrategy,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.external import (
    AWSALBStrategy,
    ExternalJWTStrategy,
    JWKSCache,
    Lookup,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.keys import KeyRing, SigningKey
from beanie.auth.oauth import OIDC
from beanie.exceptions import (
    PasskeyError,
    SecondFactorRequiredError,
    UsageError,
)
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import (
    DEFAULT_START,
    EXTERNAL_AUDIENCE,
    EXTERNAL_ISSUER,
    EXTERNAL_PROVIDER,
    MovableClock,
    ProviderClock,
    answer,
    by_hand,
    serve_jwks,
    serve_routes,
    sign_rs256_raw,
)
from tests.support.database import init, init_with_client_options

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
NEW_PASSWORD = "a brand new long enough password"
SECRET = "d secret of at least 32 bytes, ok!"
ALB_ARN = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/my-alb/1234567890abcdef"
ALB_WRONG_ARN = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/other/abcdef1234567890"


# ---- File-local Document models ----------------------------------------------


class ErrorCredUser(User):
    class Settings:
        name = "scenario_err_cred_users"


class ErrorCredIdentifier(Identifier):
    class Settings:
        name = "scenario_err_cred_identifiers"
        indexes = Identifier.Settings.indexes


class ErrorCredToken(Token):
    class Settings:
        name = "scenario_err_cred_tokens"
        indexes = Token.Settings.indexes


class ErrorCredSocial(SocialAccount):
    class Settings:
        name = "scenario_err_cred_socials"
        indexes = SocialAccount.Settings.indexes


class ErrorCredFactor(Factor):
    class Settings:
        name = "scenario_err_cred_factors"
        indexes = Factor.Settings.indexes


class ErrorCredRecoveryCode(RecoveryCode):
    class Settings:
        name = "scenario_err_cred_recovery_codes"
        indexes = RecoveryCode.Settings.indexes


class ErrorCredPasskey(PasskeyCredential):
    class Settings:
        name = "scenario_err_cred_passkeys"
        indexes = PasskeyCredential.Settings.indexes


class ErrorCredPasskeyChallenge(PasskeyChallenge):
    class Settings:
        name = "scenario_err_cred_passkey_challenges"
        indexes = PasskeyChallenge.Settings.indexes


_AFTER_RETRY_INSERT: list[Callable[[], None]] = []


class SlowRotateToken(Token):
    class Settings:
        name = "scenario_err_slow_rotate_tokens"
        indexes = Token.Settings.indexes

    @after_event(Insert)
    def advance_clock_on_insert(self) -> None:
        if _AFTER_RETRY_INSERT:
            _AFTER_RETRY_INSERT.pop(0)()


class WZeroUser(User):
    class Settings:
        name = "scenario_err_wzero_users"


class WZeroIdentifier(Identifier):
    class Settings:
        name = "scenario_err_wzero_identifiers"
        indexes = Identifier.Settings.indexes


class WZeroToken(Token):
    class Settings:
        name = "scenario_err_wzero_tokens"
        indexes = Token.Settings.indexes


# ---- Minimal real WebAuthn P-256 authenticator (no mocks) --------------------


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _totp_code(secret_b32: str, at: datetime) -> str:
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    step = int(at.timestamp()) // 30
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (
        struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    ) % 10**6
    return f"{code:06d}"


class SoftPasskeyDevice:
    """Real ECDSA P-256 WebAuthn device producing valid CBOR attestations and assertions."""

    def __init__(self, rp_id: str, origin: str, cred_id: bytes) -> None:
        self.rp_id = rp_id
        self.origin = origin
        self.cred_id = cred_id
        self._key = ec.generate_private_key(ec.SECP256R1())
        self.sign_count = 0

    def register(self, opts: dict[str, Any]) -> dict[str, Any]:
        client_data = json.dumps(
            {
                "type": "webauthn.create",
                "challenge": opts["challenge"],
                "origin": self.origin,
                "crossOrigin": False,
            }
        ).encode()
        nums = self._key.public_key().public_numbers()
        cose_key = cbor2.dumps(
            {
                1: 2,
                3: -7,
                -1: 1,
                -2: nums.x.to_bytes(32, "big"),
                -3: nums.y.to_bytes(32, "big"),
            }
        )
        rp_hash = hashlib.sha256(self.rp_id.encode()).digest()
        flags = 0x45  # UP | UV | AT
        aaguid = b"\x00" * 16
        attested = (
            aaguid
            + struct.pack(">H", len(self.cred_id))
            + self.cred_id
            + cose_key
        )
        auth_data = (
            rp_hash
            + bytes([flags])
            + struct.pack(">I", self.sign_count)
            + attested
        )
        att_obj = cbor2.dumps(
            {"fmt": "none", "attStmt": {}, "authData": auth_data}
        )
        return {
            "id": _b64u(self.cred_id),
            "rawId": _b64u(self.cred_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64u(client_data),
                "attestationObject": _b64u(att_obj),
            },
        }

    def authenticate(self, opts: dict[str, Any]) -> dict[str, Any]:
        self.sign_count += 1
        client_data = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": opts["challenge"],
                "origin": self.origin,
                "crossOrigin": False,
            }
        ).encode()
        rp_hash = hashlib.sha256(self.rp_id.encode()).digest()
        auth_data = (
            rp_hash + bytes([0x05]) + struct.pack(">I", self.sign_count)
        )
        sig = self._key.sign(
            auth_data + hashlib.sha256(client_data).digest(),
            ec.ECDSA(hashes.SHA256()),
        )
        return {
            "id": _b64u(self.cred_id),
            "rawId": _b64u(self.cred_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64u(client_data),
                "authenticatorData": _b64u(auth_data),
                "signature": _b64u(sig),
            },
        }


def _sign_ext(
    key: RSAKey,
    *,
    kid: str,
    sub: str = "u1",
    typ: str | None = "at+jwt",
    exp: Any = None,
    iat: int | None = None,
    nbf: int | None = None,
    extra_headers: dict[str, Any] | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    header: dict[str, Any] = {"alg": "RS256", "kid": kid}
    if typ is not None:
        header["typ"] = typ
    if extra_headers:
        header.update(extra_headers)
    claims: dict[str, Any] = {
        "iss": EXTERNAL_ISSUER,
        "sub": sub,
        "aud": EXTERNAL_AUDIENCE,
    }
    if exp is not None:
        claims["exp"] = exp
    if iat is not None:
        claims["iat"] = iat
    if nbf is not None:
        claims["nbf"] = nbf
    if extra_claims:
        claims.update(extra_claims)
    return sign_rs256_raw(key, header, claims)


def _sign_alb_jwt(
    key: ec.EllipticCurvePrivateKey,
    kid: str,
    signer: str,
    sub: str,
    exp: int,
) -> str:
    header = _b64u(
        json.dumps({"alg": "ES256", "kid": kid, "signer": signer}).encode()
    )
    payload = _b64u(json.dumps({"sub": sub, "exp": exp}).encode())
    signing_input = f"{header}.{payload}".encode("ascii")
    der = key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    from cryptography.hazmat.primitives.asymmetric.utils import (
        decode_dss_signature,
    )

    r, s = decode_dss_signature(der)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{payload}.{_b64u(raw_sig)}"


class GatedHasher(PasswordHasher):
    """Real hasher that pauses once inside hash() so the test can delete the user."""

    def __init__(self) -> None:
        super().__init__(scrypt_n=2**12)
        self.gated = False
        self.inside = threading.Event()
        self.go = threading.Event()

    def hash(self, password: str) -> str:
        if self.gated:
            self.inside.set()
            assert self.go.wait(20), "test never released GatedHasher"
        return super().hash(password)


# ---- AUTH-45 -----------------------------------------------------------------


async def test_disabled_user_blocks_all_credentials_reenable_restores_revoke_all_kills(
    tmp_path: Path,
) -> None:
    """AUTH-45: setting is_active=False blocks web session, API token, opaque
    access/refresh, JWT access, HTTP Basic, gateway assertion, passkey, and
    reset links; re-enabling without revoke_all restores unexpired credentials;
    disabling + revoke_all permanently invalidates stored credentials."""
    clock = MovableClock(DEFAULT_START)
    alb_key = ec.generate_private_key(ec.SECP256R1())
    alb_pem = alb_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    reset_links: list[str] = []

    def alb_route(path: str) -> Any:
        if path == "/alb-k1":
            return answer("200 OK", alb_pem, "Content-Type: text/plain")
        return answer("404 Not Found", b"")

    async with serve_routes(tmp_path, alb_route) as (alb_base, alb_transport):
        alb_strategy = AWSALBStrategy(
            region="us-east-1",
            expected_signer=ALB_ARN,
            user=Lookup("aws-alb"),
            transport=alb_transport,
            key_base_url=alb_base,
            _clock=clock,
        )
        jwt_cfg = JWTConfig(
            secret=b"s" * 32, issuer="https://app.test", audience="api"
        )
        auth = Auth(
            user_model=ErrorCredUser,
            identifier_model=ErrorCredIdentifier,
            token_model=ErrorCredToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            secrets=Secrets(current=SECRET),
            links=LinkSettings(
                on_reset_requested=lambda _u, link: reset_links.append(link)
            ),
            tokens=TokenSettings(
                policies={
                    "web": Session(),
                    "api": Bearer(ttl=timedelta(hours=1)),
                    "opaque": AccessRefresh(access_format="opaque"),
                    "mobile": AccessRefresh(access_format="jwt"),
                },
                jwt=jwt_cfg,
                backends=[
                    Backend(
                        CookieTransport("beanie_session"), SessionStrategy()
                    ),
                    Backend(BearerTransport(), JWTStrategy()),
                    Backend(BearerTransport(), TokenStrategy()),
                    Backend(BasicTransport(), BasicStrategy()),
                    Backend(
                        HeaderTransport("x-amzn-oidc-data"),
                        alb_strategy,
                        credential_source="gateway",
                    ),
                ],
            ),
            social=SocialSettings(social_model=ErrorCredSocial),
            mfa=MFARealm.required(ErrorCredFactor),
            clock=clock,
        )
        mfa = MFA(
            auth,
            issuer="Acme",
            recovery_model=ErrorCredRecoveryCode,
            passkeys=PasskeySettings(
                rp_id="example.com",
                origins=("https://example.com",),
                credential_model=ErrorCredPasskey,
                challenge_model=ErrorCredPasskeyChallenge,
            ),
        )

        async with init(
            *auth.models,
            ErrorCredFactor,
            ErrorCredRecoveryCode,
            ErrorCredPasskey,
            ErrorCredPasskeyChallenge,
        ):
            ann = await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            await auth.link_account(
                ann, ProviderIdentity(provider="aws-alb", subject="alb-ann")
            )
            web_iss = await auth.login(ann, policy="web")
            api_iss = await auth.login(ann, policy="api")
            opaque_iss = await auth.login(ann, policy="opaque")
            jwt_iss = await auth.login(ann, policy="mobile")

            # Register a passkey for ann.
            device = SoftPasskeyDevice(
                "example.com", "https://example.com", b"cred-ann-45"
            )
            reg_chal = await mfa.passkey_registration_begin(
                ann, password=PASSWORD
            )
            await mfa.passkey_registration_complete(
                ann,
                handle=reg_chal.handle,
                response=device.register(reg_chal.options),
            )
            # Issue a pending reset link while active.
            await auth.request_reset("ann@example.com")
            assert len(reset_links) == 1
            pending_reset = reset_links[0]

            basic_hdr = "Basic " + base64.b64encode(
                f"ann@example.com:{PASSWORD}".encode()
            ).decode("ascii")
            alb_token = _sign_alb_jwt(
                alb_key,
                "alb-k1",
                ALB_ARN,
                "alb-ann",
                int((clock() + timedelta(minutes=10)).timestamp()),
            )

            # Disable ann without calling revoke_all.
            await ann.set({ErrorCredUser.is_active: False})

            assert (
                await auth.identify(
                    RequestInfo(cookies={"beanie_session": web_iss.token})
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {api_iss.token}"}
                    )
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {opaque_iss.token}"}
                    )
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {jwt_iss.token}"}
                    )
                )
            ).principal is None
            assert opaque_iss.refresh_token is not None
            assert await auth.refresh(opaque_iss.refresh_token) is None
            assert (
                await auth.identify(
                    RequestInfo(headers={"authorization": basic_hdr})
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(headers={"x-amzn-oidc-data": alb_token})
                )
            ).principal is None
            assert (
                await auth.reset_password(pending_reset, NEW_PASSWORD) is None
            )

            # request_reset while disabled does not fire callback.
            await auth.request_reset("ann@example.com")
            assert len(reset_links) == 1

            # Passkey authentication refuses disabled user.
            auth_chal = await mfa.passkey_authentication_begin(ann)
            with pytest.raises(PasskeyError) as pk_err:
                await mfa.passkey_authentication_complete(
                    handle=auth_chal.handle,
                    response=device.authenticate(auth_chal.options),
                )
            assert pk_err.value.beanie_hint

            # Step 2: Re-enable ann without revoke_all -> unexpired stored credentials work again.
            await ann.set({ErrorCredUser.is_active: True})
            restored = await auth.identify(
                RequestInfo(cookies={"beanie_session": web_iss.token})
            )
            assert restored.principal is not None
            assert restored.principal.user.id == ann.id
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {api_iss.token}"}
                    )
                )
            ).principal is not None

            # Step 3: Disable AND revoke_all -> re-enable -> all stored credentials stay dead.
            clock.advance(seconds=1)
            await ann.set({ErrorCredUser.is_active: False})
            await auth.revoke_all(ann)
            await ann.set({ErrorCredUser.is_active: True})

            assert (
                await auth.identify(
                    RequestInfo(cookies={"beanie_session": web_iss.token})
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {api_iss.token}"}
                    )
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {opaque_iss.token}"}
                    )
                )
            ).principal is None
            assert (
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {jwt_iss.token}"}
                    )
                )
            ).principal is None


# ---- AUTH-47 -----------------------------------------------------------------


async def test_crafted_jwt_and_aws_alb_attacks_refused_without_leaks(
    tmp_path: Path,
) -> None:
    """AUTH-47: alg:none, HS256-with-public-PEM, embedded jwk/jku/x5u/x5c/crit,
    missing typ, ID token with nonce/at_hash/c_hash, unknown kid, future
    nbf/iat, non-numeric exp, and wrong AWS ALB signer ARN are all refused."""
    clock = MovableClock(DEFAULT_START)
    pclock = ProviderClock(DEFAULT_START)
    es_key = SigningKey.generate("ES256", kid="es-1")
    jwt_cfg = JWTConfig(
        keys=KeyRing(es_key),
        issuer="https://app.test",
        audience="api",
    )

    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_pub_pem = rsa_priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    rsa_jwk = RSAKey.import_key(rsa_priv)

    alb_key = ec.generate_private_key(ec.SECP256R1())
    alb_pem = alb_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    def alb_route(path: str) -> Any:
        if path == "/alb-k1":
            return answer("200 OK", alb_pem, "Content-Type: text/plain")
        return answer("404 Not Found", b"")

    jwks_body = json.dumps(
        {"keys": [rsa_jwk.as_dict(private=False) | {"kid": "r1"}]}
    ).encode()
    async with (
        serve_jwks(
            tmp_path,
            answer("200 OK", jwks_body, "Content-Type: application/json"),
        ) as (
            jwks_url,
            jwks_transport,
        ),
        serve_routes(tmp_path, alb_route) as (alb_base, alb_transport),
    ):
        ext_strategy = ExternalJWTStrategy(
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            jwks=JWKSCache(
                jwks_url,
                transport=jwks_transport,
                _clock=pclock.monotonic,
            ),
            user=Lookup(EXTERNAL_PROVIDER),
            _clock=pclock.now,
        )
        alb_strategy = AWSALBStrategy(
            region="us-east-1",
            expected_signer=ALB_ARN,
            user=Lookup("aws-alb"),
            transport=alb_transport,
            key_base_url=alb_base,
            _clock=clock,
        )
        auth = Auth(
            user_model=ErrorCredUser,
            identifier_model=ErrorCredIdentifier,
            token_model=ErrorCredToken,
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(
                policies={"mobile": AccessRefresh(access_format="jwt")},
                jwt=jwt_cfg,
                backends=[
                    Backend(BearerTransport(), JWTStrategy()),
                    Backend(BearerTransport(), ext_strategy),
                    Backend(
                        HeaderTransport("x-amzn-oidc-data"),
                        alb_strategy,
                        credential_source="gateway",
                    ),
                ],
            ),
            social=SocialSettings(social_model=ErrorCredSocial),
            mfa=MFARealm.disabled(),
            clock=clock,
        )

        now_ts = int(clock().timestamp())
        exp_ts = now_ts + 300

        # Build crafted tokens for ExternalJWTStrategy and local JWTConfig.
        # (1) alg: none
        alg_none = by_hand(
            {"alg": "none", "typ": "at+jwt"},
            {
                "iss": EXTERNAL_ISSUER,
                "sub": "u1",
                "aud": EXTERNAL_AUDIENCE,
                "exp": exp_ts,
            },
        )
        # (2) HS256 signed with the RSA public key PEM (key confusion attack)
        h_hs = _b64u(
            json.dumps({"alg": "HS256", "kid": "r1", "typ": "at+jwt"}).encode()
        )
        p_hs = _b64u(
            json.dumps(
                {
                    "iss": EXTERNAL_ISSUER,
                    "sub": "u1",
                    "aud": EXTERNAL_AUDIENCE,
                    "exp": exp_ts,
                }
            ).encode()
        )
        sig_hs = _b64u(
            hmac.new(
                rsa_pub_pem, f"{h_hs}.{p_hs}".encode(), hashlib.sha256
            ).digest()
        )
        hs256_confused = f"{h_hs}.{p_hs}.{sig_hs}"

        # (3) embedded jwk / jku / x5u / x5c / crit headers
        embedded_attacks = [
            _sign_ext(
                rsa_jwk,
                kid="r1",
                extra_headers={hdr: val},
                exp=exp_ts,
                iat=now_ts,
            )
            for hdr, val in (
                ("jwk", rsa_jwk.as_dict(private=False)),
                ("jku", "https://evil.example/jwks.json"),
                ("x5u", "https://evil.example/cert.pem"),
                ("x5c", ["AAAA"]),
                ("crit", ["exp"]),
            )
        ]

        # (4) missing typ header
        missing_typ = _sign_ext(
            rsa_jwk, kid="r1", typ=None, exp=exp_ts, iat=now_ts
        )

        # (5) ID token carrying nonce / at_hash / c_hash
        id_token_attacks = [
            _sign_ext(
                rsa_jwk,
                kid="r1",
                extra_claims={claim: "secret-val"},
                exp=exp_ts,
                iat=now_ts,
            )
            for claim in ("nonce", "at_hash", "c_hash")
        ]

        # (6) unknown kid
        unknown_kid = _sign_ext(
            rsa_jwk, kid="unknown-kid", exp=exp_ts, iat=now_ts
        )

        # (7) future nbf and future iat
        future_nbf = _sign_ext(
            rsa_jwk, kid="r1", exp=exp_ts + 7200, nbf=now_ts + 3600, iat=now_ts
        )
        future_iat = _sign_ext(
            rsa_jwk, kid="r1", exp=exp_ts + 7200, iat=now_ts + 3600
        )

        # (8) non-numeric exp
        non_numeric_exp = _sign_ext(
            rsa_jwk, kid="r1", exp="not-a-number", iat=now_ts
        )

        # (9) wrong AWS ALB signer ARN
        wrong_alb_signer = _sign_alb_jwt(
            alb_key, "alb-k1", ALB_WRONG_ARN, "alb-u1", exp_ts
        )

        async with init(*auth.models):
            all_bearer_attacks = [
                alg_none,
                hs256_confused,
                *embedded_attacks,
                missing_typ,
                *id_token_attacks,
                unknown_kid,
                future_nbf,
                future_iat,
                non_numeric_exp,
            ]
            for crafted in all_bearer_attacks:
                res = await auth.identify(
                    RequestInfo(headers={"authorization": f"Bearer {crafted}"})
                )
                assert res.principal is None
                assert res.reason is IdentifyReason.INVALID

            alb_res = await auth.identify(
                RequestInfo(headers={"x-amzn-oidc-data": wrong_alb_signer})
            )
            assert alb_res.principal is None
            assert alb_res.reason is IdentifyReason.INVALID

            # Public HTTP surface returns 401 with hint and never leaks raw token.
            fa = FastAPIAuth(auth)
            app = FastAPI()
            add_beanie_error_handlers(app)

            @app.get("/protected")
            async def protected(
                user: Annotated[ErrorCredUser, Depends(fa.current_user())],
            ) -> dict[str, str]:
                return {"id": str(user.id)}

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="https://example.test",
            ) as client:
                r_bad = await client.get(
                    "/protected",
                    headers={"authorization": f"Bearer {alg_none}"},
                )
                assert r_bad.status_code == 401
                assert r_bad.json()["detail"]["hint"]
                assert alg_none not in r_bad.text


# ---- AUTH-50 -----------------------------------------------------------------


async def test_mfa_gate_stays_active_until_last_factor_and_blocks_cross_user_remove() -> (
    None
):
    """AUTH-50: with TOTP + 2 passkeys, removing pk1 and pk2 keeps MFA gate
    active; disabling TOTP lifts gate; cross-user passkey_remove returns False."""
    clock = MovableClock(DEFAULT_START)
    auth = Auth(
        user_model=ErrorCredUser,
        identifier_model=ErrorCredIdentifier,
        token_model=ErrorCredToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        mfa=MFARealm.required(ErrorCredFactor),
        clock=clock,
    )
    mfa = MFA(
        auth,
        issuer="Acme",
        recovery_model=ErrorCredRecoveryCode,
        passkeys=PasskeySettings(
            rp_id="example.com",
            origins=("https://example.com",),
            credential_model=ErrorCredPasskey,
            challenge_model=ErrorCredPasskeyChallenge,
        ),
    )

    async with init(
        *auth.models,
        ErrorCredFactor,
        ErrorCredRecoveryCode,
        ErrorCredPasskey,
        ErrorCredPasskeyChallenge,
    ):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        enr = await mfa.begin_totp(ann, password=PASSWORD)
        await mfa.confirm_totp(ann, _totp_code(enr.secret, clock()))

        dev1 = SoftPasskeyDevice(
            "example.com", "https://example.com", b"ann-pk-1"
        )
        dev2 = SoftPasskeyDevice(
            "example.com", "https://example.com", b"ann-pk-2"
        )
        dev_bob = SoftPasskeyDevice(
            "example.com", "https://example.com", b"bob-pk-1"
        )

        c1 = await mfa.passkey_registration_begin(ann, password=PASSWORD)
        pk1 = await mfa.passkey_registration_complete(
            ann, handle=c1.handle, response=dev1.register(c1.options)
        )
        c2 = await mfa.passkey_registration_begin(ann, password=PASSWORD)
        pk2 = await mfa.passkey_registration_complete(
            ann, handle=c2.handle, response=dev2.register(c2.options)
        )
        cb = await mfa.passkey_registration_begin(bob, password=PASSWORD)
        pk_bob = await mfa.passkey_registration_complete(
            bob, handle=cb.handle, response=dev_bob.register(cb.options)
        )

        # Step 1: remove pk1 -> gate still active.
        assert (
            await mfa.passkey_remove(ann, pk1.credential_id, password=PASSWORD)
            is True
        )
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(ann, policy="web")

        # Step 2: remove pk2 -> TOTP still remains, gate still active.
        assert (
            await mfa.passkey_remove(ann, pk2.credential_id, password=PASSWORD)
            is True
        )
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(ann, policy="web")

        # Step 3: disable TOTP -> last factor removed -> login succeeds.
        clock.advance(seconds=30)
        await mfa.disable(ann, _totp_code(enr.secret, clock()))
        issued = await auth.login(ann, policy="web")
        assert issued.token

        # Step 4: cross-user IDOR attempt -> returns False and bob's passkey stays intact.
        assert (
            await mfa.passkey_remove(
                ann, pk_bob.credential_id, password=PASSWORD
            )
            is False
        )
        bob_keys = await mfa.passkey_list(bob)
        assert [k.credential_id for k in bob_keys] == [pk_bob.credential_id]


# ---- AUTH-59 -----------------------------------------------------------------


async def test_refresh_returns_retry_503_when_jwt_expires_mid_rotation_and_recovers() -> (
    None
):
    """AUTH-59: when clock advances past access_ttl during JWT rotation,
    auth.refresh returns RefreshRetry and POST /auth/refresh returns 503
    temporarily_unavailable; retrying with the same refresh_token succeeds."""
    _AFTER_RETRY_INSERT.clear()
    clock = MovableClock(DEFAULT_START)
    auth = Auth(
        user_model=ErrorCredUser,
        identifier_model=ErrorCredIdentifier,
        token_model=SlowRotateToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        tokens=TokenSettings(
            policies={
                "mobile": AccessRefresh(
                    access_format="jwt",
                    access_ttl=timedelta(seconds=5),
                    refresh_ttl=timedelta(days=1),
                )
            },
            jwt=JWTConfig(
                secret=b"r" * 32,
                issuer="https://app.test",
                audience="api",
            ),
        ),
        mfa=MFARealm.disabled(),
        clock=clock,
    )
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix="/auth")

    try:
        async with init(*auth.models):
            ann = await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            pair = await auth.login(ann, policy="mobile")
            assert pair.refresh_token is not None

            # Python API: advance clock past 5s access_ttl during refresh insert.
            _AFTER_RETRY_INSERT.append(lambda: clock.advance(seconds=10))
            outcome = await auth.refresh(pair.refresh_token)
            assert isinstance(outcome, RefreshRetry)

            # FastAPI POST /auth/refresh: same slow-storage trigger -> 503.
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="https://example.test",
            ) as client:
                _AFTER_RETRY_INSERT.append(lambda: clock.advance(seconds=10))
                r_503 = await client.post(
                    "/auth/refresh",
                    json={"refresh_token": pair.refresh_token},
                )
                assert r_503.status_code == 503
                assert r_503.json()["error"] == "temporarily_unavailable"

                # Step 3: retry with the exact same refresh_token under normal timing -> 200.
                r_ok = await client.post(
                    "/auth/refresh",
                    json={"refresh_token": pair.refresh_token},
                )
                assert r_ok.status_code == 200
                body = r_ok.json()
                assert body["access_token"]
                assert body["refresh_token"]
                assert body["refresh_token"] != pair.refresh_token
    finally:
        _AFTER_RETRY_INSERT.clear()


# ---- AUTH-61 -----------------------------------------------------------------


async def test_external_jwks_and_oidc_outage_grace_fail_closed_and_recovery(
    tmp_path: Path,
) -> None:
    """AUTH-61: cached JWKS continues verifying within 1h grace during upstream
    outage, fails closed with UNAVAILABLE/503 past 1h, and both JWKS and OIDC
    discovery recover automatically once upstream returns."""
    pclock = ProviderClock(DEFAULT_START)
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_jwk = RSAKey.import_key(rsa_priv)
    pub_jwk = rsa_jwk.as_dict(private=False) | {"kid": "k61"}
    upstream_down = False

    def route(path: str) -> Any:
        if upstream_down:
            return answer("500 Internal Server Error", b"down")
        if path == "/jwks.json":
            return answer(
                "200 OK",
                json.dumps({"keys": [pub_jwk]}).encode(),
                "Content-Type: application/json",
                "Cache-Control: max-age=60",
            )
        if path == "/.well-known/openid-configuration":
            doc = {
                "issuer": base_holder[0],
                "authorization_endpoint": f"{base_holder[0]}/authorize",
                "token_endpoint": f"{base_holder[0]}/token",
                "jwks_uri": f"{base_holder[0]}/jwks.json",
            }
            return answer(
                "200 OK",
                json.dumps(doc).encode(),
                "Content-Type: application/json",
            )
        return answer("404 Not Found", b"")

    base_holder: list[str] = [""]
    async with serve_routes(tmp_path, route) as (base, http_transport):
        base_holder[0] = base
        cache = JWKSCache(
            f"{base}/jwks.json",
            transport=http_transport,
            _clock=pclock.monotonic,
        )
        ext_strategy = ExternalJWTStrategy(
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            jwks=cache,
            user=Lookup(EXTERNAL_PROVIDER),
            _clock=pclock.now,
        )
        oidc = OIDC(
            "fake",
            discovery_url=f"{base}/.well-known/openid-configuration",
            client_id="cid",
            client_secret="csecret",
            transport=http_transport,
            clock=pclock.monotonic,
        )
        auth = Auth(
            user_model=ErrorCredUser,
            identifier_model=ErrorCredIdentifier,
            token_model=ErrorCredToken,
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(
                backends=[Backend(BearerTransport(), ext_strategy)]
            ),
            social=SocialSettings(social_model=ErrorCredSocial),
            mfa=MFARealm.disabled(),
            clock=pclock.now,
        )
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.get("/ext")
        async def ext_route(
            user: Annotated[ErrorCredUser, Depends(fa.current_user())],
        ) -> dict[str, str]:
            return {"id": str(user.id)}

        async with init(*auth.models):
            ann = await auth.register(
                identifiers={"email": "ann@example.com"}, password=None
            )
            await auth.link_account(
                ann,
                ProviderIdentity(provider=EXTERNAL_PROVIDER, subject="u-61"),
            )

            def make_tok() -> str:
                now_ts = int(pclock.now().timestamp())
                return _sign_ext(
                    rsa_jwk,
                    kid="k61",
                    sub="u-61",
                    exp=now_ts + 7200,
                    iat=now_ts,
                )

            # Step 1: warm JWKS and OIDC discovery caches.
            ok1 = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {make_tok()}"})
            )
            assert ok1.principal is not None
            assert ok1.principal.user.id == ann.id
            await oidc.start("https://app.test/cb")

            # Step 2: break upstream and advance within 1-hour grace (30m) -> cached JWKS still verifies.
            upstream_down = True
            pclock.advance(30 * 60)
            ok_grace = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {make_tok()}"})
            )
            assert ok_grace.principal is not None
            assert ok_grace.principal.user.id == ann.id

            # Step 3: advance past 1-hour grace -> fails closed with UNAVAILABLE / 503.
            pclock.advance(45 * 60)
            tok_fail = make_tok()
            failed = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {tok_fail}"})
            )
            assert failed.principal is None
            assert failed.reason is IdentifyReason.UNAVAILABLE

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="https://example.test",
            ) as client:
                r503 = await client.get(
                    "/ext", headers={"authorization": f"Bearer {tok_fail}"}
                )
                assert r503.status_code == 503

            # Step 4: restore upstream and advance past pause -> JWKS and OIDC recover automatically.
            upstream_down = False
            pclock.advance(5 * 60)
            recovered = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {make_tok()}"})
            )
            assert recovered.principal is not None
            assert recovered.principal.user.id == ann.id
            req = await oidc.start("https://app.test/cb")
            assert req.url.startswith(f"{base}/authorize")


# ---- AUTH-62 -----------------------------------------------------------------


async def test_reset_password_deleted_user_w0_collection_and_passwordless_user() -> (
    None
):
    """AUTH-62: reset_password returns None when user is deleted mid-reset,
    raises UsageError before hashing on w=0 collection, and refuses unbound
    reset links for passwordless OAuth users."""
    clock = MovableClock(DEFAULT_START)

    # (a) User deleted between link read and password write -> returns None.
    hasher = GatedHasher()
    links: list[str] = []
    auth = Auth(
        user_model=ErrorCredUser,
        identifier_model=ErrorCredIdentifier,
        token_model=ErrorCredToken,
        identifiers=[Identifiers.email()],
        hasher=hasher,
        secrets=Secrets(current=SECRET),
        links=LinkSettings(
            on_reset_requested=lambda _u, link: links.append(link)
        ),
        mfa=MFARealm.disabled(),
        clock=clock,
    )
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await auth.request_reset("ann@example.com")
        link = links[-1]

        hasher.gated = True
        task = asyncio.create_task(auth.reset_password(link, NEW_PASSWORD))
        assert await asyncio.to_thread(hasher.inside.wait, 10)
        await ann.delete()
        hasher.go.set()
        assert await task is None

        # (c) Passwordless OAuth user cannot be reset with an unbound link -> None.
        hasher.gated = False
        oauth_user = await auth.register(
            identifiers={"email": "oauth@example.com"}, password=None
        )
        unbound_link = auth.issue_link(
            oauth_user, "reset", ttl=timedelta(minutes=15)
        )
        assert await auth.reset_password(unbound_link, NEW_PASSWORD) is None
        reloaded = await ErrorCredUser.get(oauth_user.id)
        assert reloaded is not None
        assert reloaded.password_hash is None

    # (b) Collection with write concern w=0 -> raises UsageError before hashing and writes nothing.
    hash_calls = 0

    class CountingHasher(PasswordHasher):
        def __init__(self) -> None:
            super().__init__(scrypt_n=2**12)

        def hash(self, password: str) -> str:
            nonlocal hash_calls
            hash_calls += 1
            return super().hash(password)

    w0_links: list[str] = []
    w0_hasher = CountingHasher()
    w0_auth = Auth(
        user_model=WZeroUser,
        identifier_model=WZeroIdentifier,
        token_model=WZeroToken,
        identifiers=[Identifiers.email()],
        hasher=w0_hasher,
        secrets=Secrets(current=SECRET),
        links=LinkSettings(
            on_reset_requested=lambda _u, link: w0_links.append(link)
        ),
        mfa=MFARealm.disabled(),
        clock=clock,
    )
    async with init_with_client_options(
        *w0_auth.models, client_options={"w": "0"}
    ):
        user = await w0_auth.register(
            identifiers={"email": "w0@example.com"}, password=PASSWORD
        )
        original_hash = user.password_hash
        await w0_auth.request_reset("w0@example.com")
        w0_link = w0_links[-1]
        before_calls = hash_calls

        with pytest.raises(UsageError, match="write concern") as wc_err:
            await w0_auth.reset_password(w0_link, NEW_PASSWORD)
        assert wc_err.value.beanie_hint
        assert hash_calls == before_calls

        stored = await WZeroUser.get(user.id)
        assert stored is not None
        assert stored.password_hash == original_hash


# ---- AUTH-46 -----------------------------------------------------------------


async def test_identify_reason_precedence_and_external_jwks_unavailable_over_jwt_invalid(
    tmp_path: Path,
) -> None:
    """AUTH-46: invalid Bearer never falls through to valid cookie (401 INVALID);
    expired JWT returns EXPIRED (401); throttled Basic returns THROTTLED (429 +
    Retry-After); external JWT with JWKS 503 returns UNAVAILABLE (503) even when
    JWTStrategy precedes ExternalJWTStrategy on BearerTransport."""
    pclock = ProviderClock(DEFAULT_START)
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_jwk = RSAKey.import_key(rsa_priv)
    pub_jwk = rsa_jwk.as_dict(private=False) | {"kid": "k46"}
    jwks_down = False

    def route(path: str) -> Any:
        if jwks_down:
            return answer("503 Service Unavailable", b"jwks down")
        if path == "/jwks.json":
            return answer(
                "200 OK",
                json.dumps({"keys": [pub_jwk]}).encode(),
                "Content-Type: application/json",
                "Cache-Control: max-age=60",
            )
        return answer("404 Not Found", b"")

    async with serve_routes(tmp_path, route) as (base, http_transport):
        cache = JWKSCache(
            f"{base}/jwks.json",
            transport=http_transport,
            _clock=pclock.monotonic,
        )
        ext_strategy = ExternalJWTStrategy(
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            jwks=cache,
            user=Lookup(EXTERNAL_PROVIDER),
            _clock=pclock.now,
        )
        internal_key = SigningKey.generate("ES256", kid="internal-46")
        auth = Auth(
            user_model=ErrorCredUser,
            identifier_model=ErrorCredIdentifier,
            token_model=ErrorCredToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            throttle=LoginThrottle(
                per_user=1, window=600, clock=pclock.monotonic
            ),
            tokens=TokenSettings(
                jwt=JWTConfig(
                    keys=KeyRing(internal_key),
                    issuer="https://internal.example",
                    audience="internal-api",
                ),
                policies={
                    "web": Session(),
                    "jwt": AccessRefresh(
                        access_format="jwt",
                        access_ttl=timedelta(minutes=5),
                    ),
                    "api": Bearer(ttl=timedelta(minutes=5)),
                },
                backends=[
                    Backend(
                        CookieTransport("beanie_session"), SessionStrategy()
                    ),
                    Backend(BearerTransport(), JWTStrategy()),
                    Backend(BearerTransport(), TokenStrategy()),
                    Backend(BasicTransport(), BasicStrategy()),
                    Backend(BearerTransport(), ext_strategy),
                ],
            ),
            social=SocialSettings(social_model=ErrorCredSocial),
            mfa=MFARealm.disabled(),
            clock=pclock.now,
        )
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.get("/me")
        async def me(
            user: Annotated[ErrorCredUser, Depends(fa.current_user())],
        ) -> dict[str, str]:
            return {"id": str(user.id)}

        async with init(*auth.models):
            ann = await auth.register(
                identifiers={"email": "ann46@example.com"}, password=PASSWORD
            )
            await auth.link_account(
                ann,
                ProviderIdentity(
                    provider=EXTERNAL_PROVIDER,
                    subject="ext-ann-46",
                    email="ann46@example.com",
                ),
            )
            web_issued = await auth.login(ann, policy="web")
            jwt_issued = await auth.login(ann, policy="jwt")
            api_issued = await auth.login(ann, policy="api")
            assert hasattr(web_issued, "token")
            assert hasattr(jwt_issued, "token")
            assert hasattr(api_issued, "token")

            def assert_error_body(
                resp: httpx2.Response, *, status: int, code: str
            ) -> None:
                assert resp.status_code == status
                detail = resp.json()["detail"]
                assert set(detail) == {"message", "hint", "code"}
                assert isinstance(detail["message"], str)
                assert detail["message"].strip()
                assert isinstance(detail["hint"], str)
                assert detail["hint"].strip()
                assert detail["code"] == code

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="https://test",
            ) as client:
                # Warm the JWKS cache while upstream is healthy so Step 4 tests
                # unreachable JWKS *past grace* (not only a cold cache).
                warm_ts = int(pclock.now().timestamp())
                warm_ext_token = sign_rs256_raw(
                    rsa_jwk,
                    {"alg": "RS256", "kid": "k46", "typ": "at+jwt"},
                    {
                        "iss": EXTERNAL_ISSUER,
                        "aud": EXTERNAL_AUDIENCE,
                        "sub": "ext-ann-46",
                        "iat": warm_ts,
                        "exp": warm_ts + 600,
                    },
                )
                r_warm = await client.get(
                    "/me",
                    headers={"authorization": f"Bearer {warm_ext_token}"},
                )
                assert r_warm.status_code == 200
                assert r_warm.json() == {"id": str(ann.id)}

                # Step 1: valid session cookie + invalid Bearer -> INVALID (401, no fallthrough)
                step1 = await auth.identify(
                    RequestInfo(
                        cookies={auth.cookie_name: web_issued.token},
                        headers={"authorization": "Bearer bad-token"},
                    )
                )
                assert step1.principal is None
                assert step1.reason is IdentifyReason.INVALID
                r1 = await client.get(
                    "/me",
                    headers={
                        "cookie": f"{auth.cookie_name}={web_issued.token}",
                        "authorization": "Bearer bad-token",
                    },
                )
                assert_error_body(r1, status=401, code="unauthenticated")
                assert (
                    'error="invalid_token"' in r1.headers["www-authenticate"]
                )

                # Step 2: expired JWT AND expired opaque token -> EXPIRED (401).
                # JWTStrategy precedes TokenStrategy on BearerTransport, so the
                # expired opaque token verifies EXPIRED beats earlier INVALID.
                pclock.advance(360)
                step2_jwt = await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {jwt_issued.token}"}
                    )
                )
                assert step2_jwt.principal is None
                assert step2_jwt.reason is IdentifyReason.EXPIRED
                r2_jwt = await client.get(
                    "/me",
                    headers={"authorization": f"Bearer {jwt_issued.token}"},
                )
                assert_error_body(r2_jwt, status=401, code="unauthenticated")
                assert (
                    'error="invalid_token"'
                    in r2_jwt.headers["www-authenticate"]
                )

                step2_opaque = await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {api_issued.token}"}
                    )
                )
                assert step2_opaque.principal is None
                assert step2_opaque.reason is IdentifyReason.EXPIRED
                r2_opaque = await client.get(
                    "/me",
                    headers={"authorization": f"Bearer {api_issued.token}"},
                )
                assert_error_body(
                    r2_opaque, status=401, code="unauthenticated"
                )
                assert (
                    'error="invalid_token"'
                    in r2_opaque.headers["www-authenticate"]
                )

                # Step 3: throttled Basic auth -> THROTTLED (429 + Retry-After)
                bad_basic = base64.b64encode(
                    b"ann46@example.com:wrong-password"
                ).decode()
                await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Basic {bad_basic}"},
                        address="10.0.0.46",
                    )
                )
                step3 = await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Basic {bad_basic}"},
                        address="10.0.0.46",
                    )
                )
                assert step3.principal is None
                assert step3.reason is IdentifyReason.THROTTLED
                assert step3.retry_after is not None
                assert step3.retry_after > 0
                # Also verify 429 + Retry-After + error body through FastAPI
                await client.get(
                    "/me",
                    headers={"authorization": f"Basic {bad_basic}"},
                )
                r3 = await client.get(
                    "/me",
                    headers={"authorization": f"Basic {bad_basic}"},
                )
                assert_error_body(r3, status=429, code="too_many_attempts")
                assert int(r3.headers["retry-after"]) >= 1

                # Step 4: take JWKS down and advance past 1-hour grace -> UNAVAILABLE (503)
                jwks_down = True
                pclock.advance(3700)
                now_ts = int(pclock.now().timestamp())
                ext_token = sign_rs256_raw(
                    rsa_jwk,
                    {"alg": "RS256", "kid": "k46", "typ": "at+jwt"},
                    {
                        "iss": EXTERNAL_ISSUER,
                        "aud": EXTERNAL_AUDIENCE,
                        "sub": "ext-ann-46",
                        "iat": now_ts,
                        "exp": now_ts + 600,
                    },
                )
                step4 = await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {ext_token}"}
                    )
                )
                assert step4.principal is None
                assert step4.reason is IdentifyReason.UNAVAILABLE
                r4 = await client.get(
                    "/me",
                    headers={"authorization": f"Bearer {ext_token}"},
                )
                assert_error_body(
                    r4, status=503, code="auth_service_unavailable"
                )


# ---- AUTH-49 -----------------------------------------------------------------


async def test_mfa_second_factor_gate_and_pending_token_invalidated_by_password_change_disable_expiry_and_wrong_code() -> (
    None
):
    """AUTH-49: HTTP Basic returns SECOND_FACTOR for TOTP-enrolled user; an
    in-flight MFA pending token is rejected with 401 bad_second_step (no cookie)
    after set_password, user disable, 5-minute expiry, wrong TOTP code, or
    disallowed policy."""
    clock = MovableClock(DEFAULT_START)
    auth = Auth(
        user_model=ErrorCredUser,
        identifier_model=ErrorCredIdentifier,
        token_model=ErrorCredToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(
            backends=[
                Backend(CookieTransport("beanie_session"), SessionStrategy()),
                Backend(BearerTransport(), TokenStrategy()),
                Backend(BasicTransport(), BasicStrategy()),
            ]
        ),
        mfa=MFARealm.required(ErrorCredFactor),
        clock=clock,
    )
    mfa = MFA(auth, issuer="Acme", recovery_model=ErrorCredRecoveryCode)
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(policies=("web",)), prefix="/auth")

    async with init(*auth.models, ErrorCredFactor, ErrorCredRecoveryCode):
        ann = await auth.register(
            identifiers={"email": "ann49@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob49@example.com"}, password=PASSWORD
        )
        ann_enr = await mfa.begin_totp(ann, password=PASSWORD)
        await mfa.confirm_totp(ann, _totp_code(ann_enr.secret, clock()))
        # Distinct secret to generate a syntactically valid wrong TOTP code
        other_secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"

        # Step 1: HTTP Basic for TOTP-enrolled ann -> SECOND_FACTOR (never bypasses MFA)
        basic_ann = base64.b64encode(
            f"ann49@example.com:{PASSWORD}".encode()
        ).decode()
        identified = await auth.identify(
            RequestInfo(headers={"authorization": f"Basic {basic_ann}"})
        )
        assert identified.principal is None
        assert identified.reason is IdentifyReason.SECOND_FACTOR
        # Sanity: unenrolled bob still authenticates over Basic
        basic_bob = base64.b64encode(
            f"bob49@example.com:{PASSWORD}".encode()
        ).decode()
        bob_id = await auth.identify(
            RequestInfo(headers={"authorization": f"Basic {basic_bob}"})
        )
        assert bob_id.principal is not None
        assert bob_id.principal.user.id == bob.id

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://test",
        ) as client:

            async def start_mfa_login(pw: str) -> str:
                resp = await client.post(
                    "/auth/login",
                    json={"identifier": "ann49@example.com", "password": pw},
                )
                assert resp.status_code == 403
                body = resp.json()
                assert body["error"] == "mfa_required"
                return str(body["pending"])

            def assert_bad_second_step(resp: httpx2.Response) -> None:
                assert resp.status_code == 401
                detail = resp.json()["detail"]
                assert set(detail) == {"message", "hint", "code"}
                assert isinstance(detail["message"], str)
                assert detail["message"].strip()
                assert isinstance(detail["hint"], str)
                assert detail["hint"].strip()
                assert detail["code"] == "bad_second_step"
                assert resp.headers.get("www-authenticate", "").strip()
                assert "set-cookie" not in resp.headers

            # Step 2a: password change invalidates in-flight pending token
            # Advance 31s past the enrollment TOTP window so the code is fresh
            # (not rejected by TOTP replay protection).
            clock.advance(seconds=31)
            pending_pw = await start_mfa_login(PASSWORD)
            await auth.set_password(ann, NEW_PASSWORD)
            r_pw = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": pending_pw,
                    "code": _totp_code(ann_enr.secret, clock()),
                },
            )
            assert_bad_second_step(r_pw)

            # Step 2b: disabling user invalidates in-flight pending token
            clock.advance(seconds=31)
            pending_dis = await start_mfa_login(NEW_PASSWORD)
            ann.is_active = False
            await ann.save()
            r_dis = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": pending_dis,
                    "code": _totp_code(ann_enr.secret, clock()),
                },
            )
            assert_bad_second_step(r_dis)
            ann.is_active = True
            await ann.save()

            # Step 2c: advancing clock past 5-minute TTL invalidates pending token
            clock.advance(seconds=31)
            pending_exp = await start_mfa_login(NEW_PASSWORD)
            clock.advance(minutes=6)
            r_exp = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": pending_exp,
                    "code": _totp_code(ann_enr.secret, clock()),
                },
            )
            assert_bad_second_step(r_exp)

            # Step 2d: wrong TOTP code and disallowed policy both return 401 bad_second_step
            clock.advance(seconds=31)
            pending_wrong = await start_mfa_login(NEW_PASSWORD)
            r_wrong = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": pending_wrong,
                    "code": _totp_code(other_secret, clock()),
                },
            )
            assert_bad_second_step(r_wrong)

            clock.advance(seconds=31)
            pending_disallowed = await mfa.challenge(ann, policy="api")
            r_policy = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": pending_disallowed,
                    "code": _totp_code(ann_enr.secret, clock()),
                },
            )
            assert_bad_second_step(r_policy)

            # Positive control: after set_password and re-enable, a fresh
            # pending token + valid TOTP code succeeds (204 + Set-Cookie) and
            # yields a working session on GET /auth/me.
            clock.advance(seconds=31)
            pending_ok = await start_mfa_login(NEW_PASSWORD)
            r_ok = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": pending_ok,
                    "code": _totp_code(ann_enr.secret, clock()),
                },
            )
            assert r_ok.status_code == 204
            assert auth.cookie_name in r_ok.headers.get("set-cookie", "")
            r_me = await client.get("/auth/me")
            assert r_me.status_code == 200
            assert r_me.json()["id"] == str(ann.id)

"""Differential conformance tests for auth protocols against gold-standard references.

Covers:
1. HS256 JWT (`beanie.auth._jwt`) vs PyJWT & joserfc (RFC 7515 / RFC 9068)
2. AWS ALB `x-amzn-oidc-data` (`AWSALBStrategy`) vs PyJWT (ES256, padded/unpadded, leading-zero r/s)
3. OIDC PKCE & Basic auth (`beanie.auth.oauth`) vs RFC 7636 Appendix B & authlib
4. TOTP/HOTP (`beanie.auth._totp`) vs `cryptography` TOTP + `otpauth://` escaping & base32
5. Strict Base64url (`beanie._b64`) vs RFC 4648 Section 10 & Section 3.5 canonical encoding
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, unquote_plus, urlparse

import jwt as pyjwt
import pytest
from authlib.oauth2.rfc6749.authenticate_client import ClientAuthentication
from authlib.oauth2.rfc6749.models import ClientMixin
from authlib.oauth2.rfc6749.requests import OAuth2Request
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.twofactor.totp import TOTP as CryptoTOTP
from joserfc import jws
from joserfc.jwk import OctKey

from beanie._b64 import b64url_decode, b64url_encode
from beanie.auth import IdentifyReason, JWTConfig, _totp
from beanie.auth import _jwt as beanie_jwt
from beanie.auth.external import AWSALBStrategy
from beanie.auth.oauth import OIDC, OAuthProof
from beanie.auth.oauth._flow import code_challenge
from beanie.exceptions import TokenError
from tests.support.auth_providers import (
    DEFAULT_ISSUER,
    DEFAULT_SECRET,
    Respond,
    answer,
    serve_routes,
)

pytestmark = pytest.mark.unit

B64URL_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)
ALB_ARN = (
    "arn:aws:elasticloadbalancing:us-east-1:123456789012:"
    "loadbalancer/app/conformance-alb/1234567890abcdef"
)
ALB_OTHER_ARN = (
    "arn:aws:elasticloadbalancing:us-east-1:123456789012:"
    "loadbalancer/app/other-alb/fedcba0987654321"
)
ALB_KID = "conformance-alb-key-1"


def _sample_hs256_claims(now: datetime) -> dict[str, Any]:
    epoch = int(now.timestamp())
    return {
        "iss": DEFAULT_ISSUER,
        "sub": "user-42",
        "aud": "api",
        "exp": epoch + 900,
        "iat": epoch,
        "jti": "jti-conformance",
        "client_id": "mobile",
    }


def _flip_trailing_bit(segment: str) -> str:
    """Flip the lowest unused pad bit of a len % 4 in (2, 3) base64url segment."""
    assert len(segment) % 4 in (2, 3)
    idx = B64URL_ALPHABET.index(segment[-1])
    return segment[:-1] + B64URL_ALPHABET[idx ^ 1]


def _public_pem(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    return private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _private_pem(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _pad_b64url(segment: str) -> str:
    return segment + "=" * (-len(segment) % 4)


# ------------------------------------------------------- 1. HS256 JWT vs PyJWT


def test_hs256_bidirectional_conformance_with_pyjwt_and_joserfc() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    cfg = JWTConfig(
        issuer=DEFAULT_ISSUER, audience="api", secret=DEFAULT_SECRET
    )
    claims = _sample_hs256_claims(now)

    # Beanie -> PyJWT & joserfc
    token = beanie_jwt.encode(cfg, claims)
    pyjwt_decoded = pyjwt.decode(
        token,
        DEFAULT_SECRET,
        algorithms=["HS256"],
        audience="api",
        issuer=DEFAULT_ISSUER,
        options={"verify_exp": False},
    )
    assert pyjwt_decoded == claims
    assert pyjwt.get_unverified_header(token) == {
        "alg": "HS256",
        "typ": "at+jwt",
    }

    joserfc_obj = jws.deserialize_compact(
        token, OctKey.import_key(cfg.key), algorithms=["HS256"]
    )
    assert json.loads(joserfc_obj.payload) == claims

    # PyJWT -> Beanie
    from_pyjwt = pyjwt.encode(
        claims,
        DEFAULT_SECRET,
        algorithm="HS256",
        headers={"typ": "at+jwt"},
    )
    assert beanie_jwt.decode(cfg, from_pyjwt, now) == claims


def test_hs256_decode_rejects_malleated_non_canonical_segments() -> None:
    """Non-canonical trailing base64url bits in signature, header, or payload must fail.

    32-byte HS256 signatures have 43 base64url chars (2 trailing pad bits);
    header and payload segments with len % 4 in (2, 3) also have trailing pad
    bits. Flipping a trailing pad bit creates a distinct token string that must
    be rejected with TokenError and the expected message and hint.
    """
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    cfg = JWTConfig(
        issuer=DEFAULT_ISSUER, audience="api", secret=DEFAULT_SECRET
    )
    claims = _sample_hs256_claims(now)
    token = beanie_jwt.encode(cfg, claims)
    head, body, sig = token.split(".")
    assert len(sig) == 43
    malleated_sig = f"{head}.{body}.{_flip_trailing_bit(sig)}"
    assert malleated_sig != token

    with pytest.raises(TokenError) as caught_sig:
        beanie_jwt.decode(cfg, malleated_sig, now)
    assert caught_sig.value.message == "the signature is wrong"
    assert caught_sig.value.beanie_hint == beanie_jwt.HINT

    # Header with len % 4 == 2 (31 bytes -> 42 chars), re-signed with valid HMAC
    raw_head = b'{"alg": "HS256","typ":"at+jwt"}'
    assert len(raw_head) == 31
    malleated_head = _flip_trailing_bit(b64url_encode(raw_head))
    head_sig = b64url_encode(
        hmac.new(
            cfg.key, f"{malleated_head}.{body}".encode("ascii"), hashlib.sha256
        ).digest()
    )
    with pytest.raises(TokenError) as caught_head:
        beanie_jwt.decode(cfg, f"{malleated_head}.{body}.{head_sig}", now)
    assert caught_head.value.message == "the text is not base64url"
    assert caught_head.value.beanie_hint == beanie_jwt.HINT

    # Payload with len % 4 in (2, 3), re-signed with valid HMAC
    padded_claims = {**claims, "jti": "jti-conformance-1"}
    raw_body = json.dumps(padded_claims, separators=(",", ":")).encode()
    if len(b64url_encode(raw_body)) % 4 == 0:
        padded_claims["jti"] = "jti-conformance-12"
        raw_body = json.dumps(padded_claims, separators=(",", ":")).encode()
    malleated_body = _flip_trailing_bit(b64url_encode(raw_body))
    body_sig = b64url_encode(
        hmac.new(
            cfg.key, f"{head}.{malleated_body}".encode("ascii"), hashlib.sha256
        ).digest()
    )
    with pytest.raises(TokenError) as caught_body:
        beanie_jwt.decode(cfg, f"{head}.{malleated_body}.{body_sig}", now)
    assert caught_body.value.message == "the signature is wrong"
    assert caught_body.value.beanie_hint == beanie_jwt.HINT


# -------------------------------------------- 2. AWS ALB ES256 vs PyJWT


async def test_aws_alb_bidirectional_conformance_with_pyjwt(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_pem = _public_pem(priv)
    priv_pem = _private_pem(priv)

    claims = {
        "sub": "alb-user-1",
        "email": "alb@example.com",
        "exp": int(now.timestamp()) + 300,
    }
    headers = {
        "alg": "ES256",
        "kid": ALB_KID,
        "signer": ALB_ARN,
        "typ": "JWT",
    }

    async with serve_routes(
        tmp_path,
        lambda path: (
            answer("200 OK", pub_pem, "Content-Type: application/x-pem-file")
            if path == f"/{ALB_KID}"
            else answer("404 Not Found", b"not found")
        ),
    ) as (base, transport):
        strategy = AWSALBStrategy(
            region="us-east-1",
            expected_signer=ALB_ARN,
            provider="aws-alb",
            key_base_url=base,
            transport=transport,
            _clock=lambda: now,
        )

        # Unpadded ES256 token signed by PyJWT -> accepted by AWSALBStrategy
        unpadded = pyjwt.encode(
            claims, priv_pem, algorithm="ES256", headers=headers
        )
        assert await strategy._claims_or_reason(unpadded) == claims

        # Padded base64url segments (AWS ALB style) -> accepted by AWSALBStrategy
        # and verified back by PyJWT once padding is stripped.
        h_raw, b_raw, s_raw = unpadded.split(".")
        padded_head = _pad_b64url(h_raw)
        padded_body = _pad_b64url(b_raw)
        signing_input = f"{padded_head}.{padded_body}".encode("ascii")
        der_sig = priv.sign(signing_input, ec.ECDSA(hashes.SHA256()))
        r_int, s_int = utils.decode_dss_signature(der_sig)
        raw_sig = r_int.to_bytes(32, "big") + s_int.to_bytes(32, "big")
        padded_sig = base64.urlsafe_b64encode(raw_sig).decode("ascii")
        assert "=" in padded_sig
        padded_token = f"{padded_head}.{padded_body}.{padded_sig}"
        assert await strategy._claims_or_reason(padded_token) == claims

        # Leading-zero r AND leading-zero s bytes in 64-byte raw ECDSA signatures:
        # generate real signatures until both r_bytes[0] == 0 and s_bytes[0] == 0
        # have been verified by both PyJWT and AWSALBStrategy.
        found_leading_zero_r = False
        found_leading_zero_s = False
        for attempt in range(8192):
            if found_leading_zero_r and found_leading_zero_s:
                break
            trial_claims = {**claims, "nonce": str(attempt)}
            h_seg = b64url_encode(
                json.dumps(headers, separators=(",", ":")).encode()
            )
            b_seg = b64url_encode(
                json.dumps(trial_claims, separators=(",", ":")).encode()
            )
            trial_der = priv.sign(
                f"{h_seg}.{b_seg}".encode("ascii"), ec.ECDSA(hashes.SHA256())
            )
            r_val, s_val = utils.decode_dss_signature(trial_der)
            r_bytes = r_val.to_bytes(32, "big")
            s_bytes = s_val.to_bytes(32, "big")
            need_r = r_bytes[0] == 0 and not found_leading_zero_r
            need_s = s_bytes[0] == 0 and not found_leading_zero_s
            if need_r or need_s:
                sig_seg = b64url_encode(r_bytes + s_bytes)
                leading_zero_token = f"{h_seg}.{b_seg}.{sig_seg}"
                # Both PyJWT and AWSALBStrategy must accept the 64-byte raw r||s.
                decoded_pyjwt = pyjwt.decode(
                    leading_zero_token,
                    pub_pem,
                    algorithms=["ES256"],
                    options={"verify_exp": False},
                )
                assert decoded_pyjwt == trial_claims
                assert (
                    await strategy._claims_or_reason(leading_zero_token)
                    == trial_claims
                )
                if need_r:
                    found_leading_zero_r = True
                if need_s:
                    found_leading_zero_s = True
        assert found_leading_zero_r
        assert found_leading_zero_s

        # Negative cases: wrong signer, expired, tampered payload.
        wrong_signer = pyjwt.encode(
            claims,
            priv_pem,
            algorithm="ES256",
            headers={**headers, "signer": ALB_OTHER_ARN},
        )
        assert await strategy._claims_or_reason(wrong_signer) == (
            IdentifyReason.INVALID,
            None,
        )

        expired_claims = {**claims, "exp": int(now.timestamp()) - 120}
        expired_tok = pyjwt.encode(
            expired_claims, priv_pem, algorithm="ES256", headers=headers
        )
        assert await strategy._claims_or_reason(expired_tok) == (
            IdentifyReason.EXPIRED,
            None,
        )

        tampered_body = b64url_encode(
            json.dumps(
                {**claims, "sub": "evil"}, separators=(",", ":")
            ).encode()
        )
        tampered = f"{h_raw}.{tampered_body}.{s_raw}"
        assert await strategy._claims_or_reason(tampered) == (
            IdentifyReason.INVALID,
            None,
        )
        with pytest.raises(pyjwt.InvalidSignatureError):
            pyjwt.decode(
                tampered,
                pub_pem,
                algorithms=["ES256"],
                options={"verify_exp": False},
            )


# ------------------------------------ 3. OIDC / PKCE vs RFC 7636 & authlib


def test_pkce_s256_matches_rfc_7636_appendix_b_and_authlib() -> None:
    # RFC 7636 Appendix B exact test vector
    rfc_verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    rfc_challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert code_challenge(rfc_verifier) == rfc_challenge
    assert create_s256_code_challenge(rfc_verifier) == rfc_challenge

    # Differential check across varied verifier lengths (43..128) & RFC 7636 unreserved chars
    verifiers = [
        "a" * 43,
        "Z" * 128,
        "0123456789-._~" * 4,
        "AbCdEfGhIjKlMnOpQrStUvWxYz-._~0123456789abcdef",
        "~._-" * 16 + "XYZ",
    ]
    for verifier in verifiers:
        assert code_challenge(verifier) == create_s256_code_challenge(verifier)


@pytest.mark.parametrize(
    "client_id, client_secret, check_authlib",
    [
        ("id:with:colon", "sec:ret:val", True),
        ("pct%20id", "plus+secret/a?b=1&c=2", True),
        ("client with spaces:1", "secret with + and %25", False),
    ],
)
async def test_oidc_basic_auth_encoding_matches_rfc_6749_and_authlib(
    tmp_path: Path,
    client_id: str,
    client_secret: str,
    check_authlib: bool,
) -> None:
    captured: list[bytes] = []
    base_url = [""]

    def route(path: str) -> Respond:
        if path == "/.well-known/openid-configuration":
            body = json.dumps(
                {
                    "issuer": base_url[0],
                    "authorization_endpoint": f"{base_url[0]}/auth",
                    "token_endpoint": f"{base_url[0]}/token",
                    "jwks_uri": f"{base_url[0]}/jwks",
                    "token_endpoint_auth_methods_supported": [
                        "client_secret_basic"
                    ],
                }
            ).encode()
        else:
            body = json.dumps({"id_token": "stub.id.token"}).encode()
        return answer("200 OK", body, "Content-Type: application/json")

    async with serve_routes(tmp_path, route, captured) as (base, transport):
        base_url[0] = base
        provider = OIDC(
            "conformance",
            discovery_url=f"{base}/.well-known/openid-configuration",
            client_id=client_id,
            client_secret=client_secret,
            transport=transport,
        )
        proof = OAuthProof(
            code="code-1",
            redirect_uri="https://app.example/cb",
            nonce="nonce-1",
            code_verifier="v" * 43,
        )
        assert await provider._exchange(proof) == "stub.id.token"

    token_req = next(
        req.decode("latin1")
        for req in captured
        if req.startswith(b"POST /token ")
    )
    auth_line = next(
        line
        for line in token_req.splitlines()
        if line.lower().startswith("authorization:")
    )
    auth_value = auth_line.split(":", 1)[1].strip()
    assert auth_value.startswith("Basic ")

    # RFC 6749 Section 2.3.1: form-urlencoded parts separated by ':' then base64
    decoded_pair = base64.b64decode(auth_value.split(" ", 1)[1]).decode(
        "ascii"
    )
    raw_id, raw_secret = decoded_pair.split(":", 1)
    assert unquote_plus(raw_id) == client_id
    assert unquote_plus(raw_secret) == client_secret

    # For non-space reserved chars (:, %, +, /, ?, &, =), authlib's public
    # RFC 6749 ClientAuthentication must authenticate the exact credentials.
    if check_authlib:
        seen_client_id: list[str] = []

        expected_secret = client_secret

        class AuthlibClient(ClientMixin):
            def check_endpoint_auth_method(
                self, method: str, endpoint: str
            ) -> bool:
                return method == "client_secret_basic" and endpoint == "token"

            def check_client_secret(self, client_secret: str) -> bool:
                return client_secret == expected_secret

        def query_client(found_id: str) -> ClientMixin:
            seen_client_id.append(found_id)
            return AuthlibClient()

        authenticator = ClientAuthentication(query_client)
        request = OAuth2Request(
            "POST",
            "https://idp.example/token",
            headers={"Authorization": auth_value},
        )
        authed = authenticator.authenticate(
            request, ["client_secret_basic"], "token"
        )
        assert isinstance(authed, AuthlibClient)
        assert seen_client_id == [client_id]


# ---------------------------------------- 4. TOTP / HOTP vs cryptography


@pytest.mark.parametrize(
    "algorithm, crypto_hash, secret",
    [
        ("sha1", hashes.SHA1(), b"12345678901234567890"),
        ("sha256", hashes.SHA256(), b"12345678901234567890123456789012"),
        (
            "sha512",
            hashes.SHA512(),
            b"1234567890123456789012345678901234567890123456789012345678901234",
        ),
    ],
)
@pytest.mark.parametrize("digits", [6, 8])
def test_totp_matches_cryptography_across_hashes_digits_and_timestamps(
    algorithm: str,
    crypto_hash: hashes.SHA1 | hashes.SHA256 | hashes.SHA512,
    secret: bytes,
    digits: int,
) -> None:
    reference = CryptoTOTP(secret, digits, crypto_hash, 30)
    timestamps = (
        0,
        1,
        29,
        30,
        59,
        60,
        1_111_111_109,
        1_111_111_111,
        1_234_567_890,
        1_700_000_000,
        2_000_000_000,
        20_000_000_000,
    )
    for ts in timestamps:
        moment = datetime.fromtimestamp(ts, tz=UTC)
        step = _totp.step_of(moment, period=30)
        got = _totp.hotp(secret, step, digits=digits, algorithm=algorithm)
        expected = reference.generate(ts).decode("ascii")
        assert got == expected


@pytest.mark.parametrize(
    "issuer, account",
    [
        ("Acme:Corp", "ann:ops@example.com"),
        ("My App & Co=1", "user name+tag@example.com"),
        (
            "Cafe \u00e9t\u00e9",
            "\u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044c@example.com",
        ),
        ("A/B?x=1#frag", "u%20v&digits=8"),
    ],
)
def test_otpauth_uri_escapes_reserved_and_unicode_names_without_injection(
    issuer: str, account: str
) -> None:
    secret = _totp.new_secret()
    uri = _totp.otpauth_uri(
        secret, account, issuer, digits=6, period=30, algorithm="sha256"
    )
    parsed = urlparse(uri)
    assert parsed.scheme == "otpauth"
    assert parsed.netloc == "totp"

    # Label has exactly one unescaped ':' separating escaped issuer and account
    label = parsed.path.lstrip("/")
    raw_issuer, raw_account = label.split(":", 1)
    assert ":" not in raw_issuer
    assert unquote(raw_issuer) == issuer
    assert unquote(raw_account) == account

    params = parse_qs(parsed.query, strict_parsing=True)
    assert set(params) == {"secret", "issuer", "algorithm", "digits", "period"}
    assert params["secret"] == [secret]
    assert params["issuer"] == [issuer]
    assert params["algorithm"] == ["SHA256"]
    assert params["digits"] == ["6"]
    assert params["period"] == ["30"]


def test_totp_base32_normalization_accepts_lowercase_spaces_and_padding() -> (
    None
):
    raw_secret = b"12345678901234567890"
    canonical = base64.b32encode(raw_secret).decode("ascii").rstrip("=")
    moment = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    code = _totp.hotp(raw_secret, _totp.step_of(moment))
    expected_step = _totp.step_of(moment)

    variants = [
        canonical,
        canonical.lower(),
        f"  {canonical[:4]} {canonical[4:8]} {canonical[8:]}  ",
        base64.b32encode(raw_secret).decode("ascii"),  # with '=' padding
    ]
    for variant in variants:
        assert _totp.check(variant, code, moment) == expected_step
        assert (
            _totp.check(variant, code, moment + timedelta(seconds=30))
            == expected_step
        )


# ----------------------------------------- 5. Strict Base64url vs RFC 4648


@pytest.mark.parametrize(
    "raw, expected",
    [
        # RFC 4648 Section 10 test vectors (unpadded base64url)
        (b"", ""),
        (b"f", "Zg"),
        (b"fo", "Zm8"),
        (b"foo", "Zm9v"),
        (b"foob", "Zm9vYg"),
        (b"fooba", "Zm9vYmE"),
        (b"foobar", "Zm9vYmFy"),
        # URL-safe '-' and '_' characters (RFC 4648 Table 2)
        (b"\xfb\xff\xfe", "-__-"),
    ],
)
def test_b64url_matches_rfc_4648_section_10_vectors(
    raw: bytes, expected: str
) -> None:
    assert b64url_encode(raw) == expected
    assert b64url_decode(expected) == raw


@pytest.mark.parametrize(
    "non_canonical",
    [
        "AB",
        "AR",
        "A_",
        "AAB",
        "AAC",
        "AAD",
        "AAAAAB",
        "AAAAAAB",
        "Zm9vAB",
        "Zm9vAAB",
    ],
)
def test_b64url_decode_rejects_non_canonical_trailing_bits(
    non_canonical: str,
) -> None:
    """RFC 4648 Section 3.5: non-zero trailing pad bits must be rejected."""
    with pytest.raises(TokenError) as caught_token:
        b64url_decode(non_canonical, TokenError)
    assert caught_token.value.message == "the text is not base64url"

    with pytest.raises(ValueError) as caught_value:
        b64url_decode(non_canonical)
    assert str(caught_value.value) == "the text is not base64url"


@pytest.mark.parametrize(
    "canonical, expected",
    [
        ("AA", b"\x00"),
        ("AQ", b"\x01"),
        ("AAA", b"\x00\x00"),
        ("AAE", b"\x00\x01"),
    ],
)
def test_b64url_decode_accepts_canonical_trailing_zero_bits(
    canonical: str, expected: bytes
) -> None:
    decoded = b64url_decode(canonical, TokenError)
    assert decoded == expected
    assert b64url_encode(decoded) == canonical

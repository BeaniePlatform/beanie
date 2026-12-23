"""Real local HTTPS/TLS providers and JWT token builders for auth tests.

No Document or BaseModel classes live here (Tests-rules.md section 1).
All network tests use a real local TLS server on a free loopback port.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
import ssl
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, cast

import httpx2
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils
from cryptography.x509.oid import NameOID
from joserfc import jws
from joserfc.jwk import ECKey, OKPKey, RSAKey

from beanie.auth import JWTConfig
from beanie.auth.external import ExternalJWTStrategy, JWKSCache, Lookup
from beanie.auth.keys import AnyKey, KeyRing, SigningKey
from beanie.auth.oauth import OIDC, OAuthProof
from beanie.exceptions import OAuthError
from tests.support.servers import FREE_PORT, LOCALHOST

Respond = Callable[[asyncio.StreamWriter], Awaitable[None]]

TLS_HOST: Final = "localhost"
DEFAULT_START: Final = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
DEFAULT_SECRET: Final = "a-secret-of-at-least-thirty-two-bytes!"
DEFAULT_ISSUER: Final = "https://api.example.com"
EXTERNAL_ISSUER: Final = "https://idp.example.test/"
EXTERNAL_AUDIENCE: Final = "my-api"
EXTERNAL_PROVIDER: Final = "idp"
HUGE_TIME: Final = 10**400
MISSING: Final = object()
LOGOUT_EVENT: Final = "http://schemas.openid.net/event/backchannel-logout"
OIDC_NONCE: Final = "nonce-1"
OIDC_PROOF: Final = OAuthProof(
    code="code",
    redirect_uri="https://app.example/cb",
    nonce=OIDC_NONCE,
    code_verifier="v" * 43,
)


def make_certificate(name: str) -> tuple[bytes, bytes, bytes]:
    """A CA and a server certificate for `name`, as PEM bytes."""

    def make_key() -> rsa.RSAPrivateKey:
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    now = dt.datetime.now(dt.UTC)

    def builder(
        subject: x509.Name,
        issuer: x509.Name,
        public: rsa.RSAPublicKey,
    ) -> x509.CertificateBuilder:
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(hours=1))
        )

    ca_key = make_key()
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-ca")])
    ca = (
        builder(ca_name, ca_name, ca_key.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    server_key = make_key()
    leaf = (
        builder(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]),
            ca_name,
            server_key.public_key(),
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                ca_key.public_key()
            ),
            False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    return (
        ca.public_bytes(pem),
        leaf.public_bytes(pem),
        server_key.private_bytes(
            pem,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ),
    )


def answer(status_line: str, body: bytes, *extra: str) -> Respond:
    """Build a raw HTTP/1.1 response writer."""
    head = (
        f"HTTP/1.1 {status_line}\r\n"
        + "".join(f"{line}\r\n" for line in extra)
        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )

    async def respond(writer: asyncio.StreamWriter) -> None:
        writer.write(head.encode("latin-1") + body)
        await writer.drain()

    return respond


async def _whole_request(reader: asyncio.StreamReader, head: bytes) -> bytes:
    length = 0
    for line in head.split(b"\r\n"):
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value)
    return head + await reader.readexactly(length)


def _request_path(head: bytes) -> str:
    return head.split(b" ", 2)[1].decode("ascii")


@asynccontextmanager
async def serve_routes(
    tmp_path: Path,
    route: Callable[[str], Respond],
    requests: list[bytes] | None = None,
) -> AsyncIterator[tuple[str, httpx2.AsyncHTTPTransport]]:
    """Run a real local TLS HTTP server on a free port with path routing."""
    ca, certificate, private_key = make_certificate(TLS_HOST)
    certificate_path = tmp_path / "jwks.pem"
    key_path = tmp_path / "jwks-key.pem"
    certificate_path.write_bytes(certificate)
    key_path.write_bytes(private_key)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(certificate_path, key_path)
    client_tls = ssl.create_default_context(cadata=ca.decode("ascii"))

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        with suppress(ConnectionError, ssl.SSLError):
            try:
                async with asyncio.timeout(5):
                    head = await reader.readuntil(b"\r\n\r\n")
                    if requests is not None:
                        requests.append(await _whole_request(reader, head))
                    await route(_request_path(head))(writer)
                    await writer.drain()
            finally:
                writer.close()
                async with asyncio.timeout(5):
                    await writer.wait_closed()

    def connect(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        handlers.create_task(handle(reader, writer))

    async with (
        asyncio.TaskGroup() as handlers,
        await asyncio.start_server(
            connect,
            LOCALHOST,
            FREE_PORT,
            ssl=server_tls,
            ssl_handshake_timeout=5,
            ssl_shutdown_timeout=5,
        ) as server,
        aclosing(
            httpx2.AsyncHTTPTransport(verify=client_tls, trust_env=False)
        ) as transport,
    ):
        port = server.sockets[0].getsockname()[1]
        yield f"https://{TLS_HOST}:{port}", transport


@asynccontextmanager
async def serve_jwks(
    tmp_path: Path,
    respond: Respond,
    requests: list[bytes] | None = None,
) -> AsyncIterator[tuple[str, httpx2.AsyncHTTPTransport]]:
    """Run a real local TLS server serving `respond` at /.well-known/jwks.json."""
    async with serve_routes(tmp_path, lambda _path: respond, requests) as (
        base,
        transport,
    ):
        yield f"{base}/.well-known/jwks.json", transport


def b64(data: dict[str, Any] | bytes) -> str:
    """Base64url encode JSON object or bytes without padding."""
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def jwt_parts(token: str) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Decode compact JWT header and payload without verifying the signature."""
    header, payload, signature = token.split(".")

    def load(part: str) -> dict[str, Any]:
        return json.loads(
            base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
        )

    return load(header), load(payload), signature


def by_hand(header: dict[str, Any], claims: dict[str, Any]) -> str:
    """Build a compact JWT with a dummy signature."""
    return f"{b64(header)}.{b64(claims)}.{b64(b'x' * 64)}"


def hs256_token(
    header: dict[str, Any],
    payload: dict[str, Any],
    secret: str = DEFAULT_SECRET,
) -> str:
    """Sign a compact JWT with HS256 using the exact header and payload."""
    signing = f"{b64(header)}.{b64(payload)}"
    digest = hmac.new(secret.encode(), signing.encode(), hashlib.sha256)
    return f"{signing}.{b64(digest.digest())}"


def keyed_token(
    key: SigningKey,
    header: dict[str, Any],
    payload: dict[str, Any],
) -> str:
    """Sign a compact JWT with an asymmetric SigningKey."""
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return jws.serialize_compact(
        header, raw, cast(AnyKey, key.key), algorithms=[key.alg]
    )


def secret_jwt_config(**changes: Any) -> JWTConfig:
    values: dict[str, Any] = {
        "secret": DEFAULT_SECRET,
        "issuer": DEFAULT_ISSUER,
        "audience": "api",
    }
    return JWTConfig(**{**values, **changes})


def keys_jwt_config(*keys: SigningKey, **changes: Any) -> JWTConfig:
    ring = KeyRing(*keys) if keys else KeyRing(SigningKey.generate(kid="k1"))
    values: dict[str, Any] = {
        "keys": ring,
        "issuer": DEFAULT_ISSUER,
        "audience": "api",
    }
    return JWTConfig(**{**values, **changes})


class MovableClock:
    """Callable UTC wall clock for Auth tests that advance time explicitly."""

    def __init__(self, start: datetime = DEFAULT_START) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: Any) -> None:
        self.now += timedelta(**kwargs)


class ProviderClock:
    """Wall time for JWT claim checks and monotonic time for JWKS cache."""

    def __init__(self, wall: datetime | None = None) -> None:
        self.wall = wall or datetime.now(UTC)
        self.mono = 1000.0

    def now(self) -> datetime:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.wall += timedelta(seconds=seconds)
        self.mono += seconds


class LocalIdP:
    """Configurable local identity provider backed by a real TLS server."""

    def __init__(self) -> None:
        self.keys: dict[str, RSAKey | ECKey | OKPKey] = {
            "k1": RSAKey.generate_key(2048, {"kid": "k1"})
        }
        self.calls = 0
        self.status = 200
        self.cache_control: str | None = None
        self.body_override: bytes | None = None
        self.extra_jwks: list[Any] = []
        self.redirect = False
        self.jwk_extra: dict[str, dict[str, Any]] = {}

    def add_key(self, kid: str) -> RSAKey:
        key = RSAKey.generate_key(2048, {"kid": kid})
        self.keys[kid] = key
        return key

    def document(self) -> dict[str, Any]:
        keys: list[Any] = []
        for kid, key in self.keys.items():
            jwk = key.as_dict(private=False)
            jwk.update(self.jwk_extra.get(kid, {}))
            keys.append(jwk)
        return {"keys": keys + self.extra_jwks}

    async def respond(self, writer: asyncio.StreamWriter) -> None:
        self.calls += 1
        if self.redirect:
            await answer(
                "302 Found", b"", "Location: https://evil.example/jwks"
            )(writer)
            return
        if self.status != 200:
            await answer(f"{self.status} Error", b"")(writer)
            return
        extra: list[str] = ["Content-Type: application/jwk-set+json"]
        if self.cache_control:
            extra.append(f"Cache-Control: {self.cache_control}")
        body = (
            self.body_override
            if self.body_override is not None
            else json.dumps(self.document()).encode("utf-8")
        )
        await answer("200 OK", body, *extra)(writer)

    def token(
        self,
        kid: str = "k1",
        *,
        header: dict[str, Any] | None = None,
        key: Any = None,
        alg: str = "RS256",
        **changes: Any,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": EXTERNAL_ISSUER,
            "sub": "idp-user-1",
            "aud": EXTERNAL_AUDIENCE,
            "iat": now,
            "exp": now + 600,
            "email": "ann@example.com",
            "email_verified": True,
            "name": "Ann",
        }
        claims.update(changes)
        head: dict[str, Any] = {
            "alg": alg,
            "kid": kid,
            "typ": "at+jwt",
            **(header or {}),
        }
        signing = key or self.keys[kid]
        return jws.serialize_compact(
            head, json.dumps(claims).encode(), signing, algorithms=[alg]
        )


@asynccontextmanager
async def serve_idp(
    tmp_path: Path,
    idp: LocalIdP,
    clock: ProviderClock,
    *,
    cache_options: Mapping[str, Any] | None = None,
    **strategy_options: Any,
) -> AsyncIterator[
    tuple[str, httpx2.AsyncHTTPTransport, JWKSCache, ExternalJWTStrategy]
]:
    """Serve `idp` over real local HTTPS and yield (url, transport, cache, strategy)."""
    async with serve_jwks(tmp_path, idp.respond) as (url, transport):
        cache = JWKSCache(
            url,
            transport=transport,
            _clock=clock.monotonic,
            **(cache_options or {}),
        )
        opts = dict(strategy_options)
        user_mapping = opts.pop("user", Lookup(EXTERNAL_PROVIDER))
        strategy = ExternalJWTStrategy(
            jwks=cache,
            issuer=opts.pop("issuer", EXTERNAL_ISSUER),
            audience=opts.pop("audience", EXTERNAL_AUDIENCE),
            user=user_mapping,
            _clock=clock.now,
            **opts,
        )
        yield url, transport, cache, strategy


def _sign_rs256_bytes(key: RSAKey, header: bytes, payload: bytes) -> str:
    signing = f"{b64(header)}.{b64(payload)}"
    signature = key.raw_value.sign(
        signing.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
    )
    return f"{signing}.{b64(signature)}"


def sign_rs256_raw(
    key: RSAKey, header: Mapping[str, Any], payload: Mapping[str, Any]
) -> str:
    """Sign arbitrary header and payload dicts with a real RS256 key."""
    return _sign_rs256_bytes(
        key,
        json.dumps(header, separators=(",", ":")).encode("utf-8"),
        json.dumps(payload, separators=(",", ":")).encode("utf-8"),
    )


def sign_signing_key_raw(
    key: SigningKey, header: Mapping[str, Any], payload: Mapping[str, Any]
) -> str:
    """Sign arbitrary header and payload dicts with a real SigningKey (ES256/RS256/Ed25519)."""
    head_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signing = f"{b64(head_bytes)}.{b64(body_bytes)}"
    raw_key = cast(Any, key.key).raw_value
    if key.alg == "ES256":
        der_sig = raw_key.sign(
            signing.encode("ascii"), ec.ECDSA(hashes.SHA256())
        )
        r_val, s_val = utils.decode_dss_signature(der_sig)
        sig_bytes = r_val.to_bytes(32, "big") + s_val.to_bytes(32, "big")
    elif key.alg == "RS256":
        sig_bytes = raw_key.sign(
            signing.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
        )
    else:
        sig_bytes = raw_key.sign(signing.encode("ascii"))
    return f"{signing}.{b64(sig_bytes)}"


def _merge_without_missing(
    base: Mapping[str, Any], changes: Mapping[str, Any]
) -> dict[str, Any]:
    merged = {**base, **changes}
    return {k: v for k, v in merged.items() if v is not MISSING}


@dataclass
class OidcProviderPair:
    """One real HTTPS provider serving both ExternalJWTStrategy and OIDC."""

    base: str
    key: RSAKey
    external: ExternalJWTStrategy
    oidc: OIDC
    served: dict[str, str] = field(default_factory=dict)

    def times(self) -> dict[str, int]:
        now = int(time.time())
        return {"iat": now, "exp": now + 600}

    def token(
        self,
        base: Mapping[str, Any],
        claims: Mapping[str, Any] | None = None,
        header: Mapping[str, Any] | None = None,
    ) -> str:
        head = _merge_without_missing(
            {"alg": "RS256", "kid": "k1", "typ": "at+jwt"}, header or {}
        )
        body = _merge_without_missing(base, claims or {})
        return _sign_rs256_bytes(
            self.key, json.dumps(head).encode(), json.dumps(body).encode()
        )

    def access_claims(self) -> dict[str, Any]:
        return {
            "iss": self.base,
            "sub": "user-1",
            "aud": EXTERNAL_AUDIENCE,
            "azp": EXTERNAL_AUDIENCE,
            **self.times(),
        }

    def id_claims(self) -> dict[str, Any]:
        return {**self.access_claims(), "nonce": OIDC_NONCE}

    def logout_claims(self) -> dict[str, Any]:
        return {
            "iss": self.base,
            "sub": "user-1",
            "aud": EXTERNAL_AUDIENCE,
            "azp": EXTERNAL_AUDIENCE,
            "jti": "jti-1",
            "events": {LOGOUT_EVENT: {}},
            **self.times(),
        }

    async def accepted_by_oidc(self, token: str) -> bool:
        self.served["id_token"] = token
        try:
            await self.oidc.identify(OIDC_PROOF)
        except OAuthError:
            return False
        return True

    async def accepted_by_logout(self, token: str) -> bool:
        try:
            await self.oidc.logout_request(token)
        except OAuthError:
            return False
        return True


@asynccontextmanager
async def served_oidc_pair(
    tmp_path: Path,
    *,
    offered: tuple[str, ...] = ("RS256",),
    **external_options: Any,
) -> AsyncIterator[OidcProviderPair]:
    """Run one real HTTPS server for ExternalJWTStrategy and OIDC together."""
    key = RSAKey.generate_key(2048, {"kid": "k1"})
    served: dict[str, str] = {}
    holder: dict[str, str] = {}

    def json_reply(document: Any) -> Respond:
        return answer("200 OK", json.dumps(document).encode())

    async def token_endpoint(writer: asyncio.StreamWriter) -> None:
        await json_reply({"id_token": served["id_token"]})(writer)

    def route(path: str) -> Respond:
        base = holder["base"]
        if path == "/.well-known/openid-configuration":
            return json_reply(
                {
                    "issuer": base,
                    "authorization_endpoint": f"{base}/authorize",
                    "token_endpoint": f"{base}/token",
                    "jwks_uri": f"{base}/jwks",
                    "response_types_supported": ["code"],
                    "subject_types_supported": ["public"],
                    "id_token_signing_alg_values_supported": list(offered),
                }
            )
        if path == "/jwks":
            return json_reply({"keys": [key.as_dict(private=False)]})
        if path == "/token":
            return token_endpoint
        return answer("404 Not Found", b"")

    async with serve_routes(tmp_path, route) as (base, transport):
        holder["base"] = base
        external = ExternalJWTStrategy(
            JWKSCache(f"{base}/jwks", transport=transport),
            issuer=base,
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
            **external_options,
        )
        oidc = OIDC(
            "fake",
            discovery_url=f"{base}/.well-known/openid-configuration",
            client_id=EXTERNAL_AUDIENCE,
            client_secret="secret",
            transport=transport,
        )
        yield OidcProviderPair(base, key, external, oidc, served)

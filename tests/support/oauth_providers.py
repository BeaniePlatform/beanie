"""Real local TLS OIDC and GitHub servers for OAuth tests.

No Document or BaseModel classes live here (Tests-rules.md section 1).
All network traffic goes over real local TLS sockets on a free loopback port.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import ssl
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import aclosing, asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlencode

import httpx2
from joserfc import jwt
from joserfc.jwk import RSAKey

from beanie.auth import ProviderIdentity
from beanie.auth.oauth import OAuthProof
from tests.support.auth_providers import TLS_HOST, make_certificate
from tests.support.servers import FREE_PORT, LOCALHOST

ISSUER = "https://idp.example.test"


def code_challenge(verifier: str) -> str:
    """Compute the RFC 7636 S256 code challenge for `verifier`."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _new_key() -> RSAKey:
    return RSAKey.generate_key(2048, {"kid": "key-1"})


@dataclass(slots=True)
class LocalRequest:
    """Parsed HTTP/1.1 request received by a local test server."""

    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: bytes

    @property
    def host(self) -> str:
        return self.headers.get("x-original-host") or self.headers.get(
            "host", ""
        )


@dataclass(slots=True)
class LocalResponse:
    """HTTP/1.1 response sent by a local test server."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    chunks: Iterable[bytes] | None = None

    @classmethod
    def json_body(
        cls,
        data: Any,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> LocalResponse:
        merged = {"Content-Type": "application/json", **(headers or {})}
        return cls(
            status=status,
            body=json.dumps(data).encode("utf-8"),
            headers=merged,
        )


class LoopbackRoutingTransport(httpx2.AsyncBaseTransport):
    """Routes external HTTPS hostnames to a real local TLS server on loopback."""

    def __init__(
        self,
        inner: httpx2.AsyncHTTPTransport,
        *,
        host: str = TLS_HOST,
        port: int,
    ) -> None:
        self._inner = inner
        self._host = host
        self._port = port

    async def handle_async_request(
        self, request: httpx2.Request
    ) -> httpx2.Response:
        original_host = request.url.host
        routed_url = request.url.copy_with(
            scheme="https",
            host=self._host,
            port=self._port,
        )
        headers = httpx2.Headers(request.headers)
        headers["x-original-host"] = original_host
        headers["host"] = f"{self._host}:{self._port}"
        forwarded = httpx2.Request(
            request.method,
            routed_url,
            headers=headers,
            content=request.content,
            extensions=request.extensions,
        )
        return await self._inner.handle_async_request(forwarded)

    async def aclose(self) -> None:
        await self._inner.aclose()


async def _read_http_request(
    reader: asyncio.StreamReader,
) -> LocalRequest:
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head[:-4].decode("latin-1").split("\r\n")
    request_line = lines[0].split(" ", 2)
    method = request_line[0]
    target = request_line[1]
    path, _, query = target.partition("?")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name:
            headers[name.strip().lower()] = value.strip()
    length = int(headers.get("content-length", "0"))
    body = await reader.readexactly(length) if length > 0 else b""
    return LocalRequest(
        method=method,
        path=path,
        query=query,
        headers=headers,
        body=body,
    )


async def _write_http_response(
    writer: asyncio.StreamWriter, response: LocalResponse
) -> None:
    if response.chunks is not None:
        extra = "".join(f"{k}: {v}\r\n" for k, v in response.headers.items())
        head = (
            f"HTTP/1.1 {response.status} OK\r\n"
            f"{extra}"
            "Transfer-Encoding: chunked\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode("latin-1"))
        await writer.drain()
        for chunk in response.chunks:
            if not chunk:
                continue
            writer.write(
                f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n"
            )
            await writer.drain()
            await asyncio.sleep(0)
        writer.write(b"0\r\n\r\n")
        await writer.drain()
        return

    extra = "".join(f"{k}: {v}\r\n" for k, v in response.headers.items())
    head = (
        f"HTTP/1.1 {response.status} OK\r\n"
        f"{extra}"
        f"Content-Length: {len(response.body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    writer.write(head.encode("latin-1") + response.body)
    await writer.drain()


@asynccontextmanager
async def serve_local_tls(
    tmp_path: Path,
    handler: Callable[[LocalRequest], LocalResponse],
) -> AsyncIterator[tuple[str, int, bytes, LoopbackRoutingTransport]]:
    """Run a real local TLS server and yield (base_url, port, ca_pem, transport)."""
    ca, certificate, private_key = make_certificate(TLS_HOST)
    cert_path = tmp_path / "oauth-server.pem"
    key_path = tmp_path / "oauth-server-key.pem"
    cert_path.write_bytes(certificate)
    key_path.write_bytes(private_key)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert_path, key_path)
    client_tls = ssl.create_default_context(cadata=ca.decode("ascii"))

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        with suppress(
            ConnectionError,
            ssl.SSLError,
            asyncio.IncompleteReadError,
            TimeoutError,
        ):
            try:
                async with asyncio.timeout(5):
                    request = await _read_http_request(reader)
                    response = handler(request)
                    await _write_http_response(writer, response)
            finally:
                writer.close()
                with suppress(ConnectionError, ssl.SSLError, TimeoutError):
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
        ) as inner,
    ):
        port = server.sockets[0].getsockname()[1]
        routing = LoopbackRoutingTransport(inner, host=TLS_HOST, port=port)
        yield f"https://{TLS_HOST}:{port}", port, ca, routing


@dataclass(slots=True)
class _Grant:
    claims: dict[str, Any]
    client_id: str
    redirect_uri: str
    nonce: str | None
    challenge: str | None
    used: bool = False


@dataclass(slots=True)
class LocalOIDC:
    """Configurable OIDC identity provider served over real local TLS."""

    issuer: str = ISSUER
    client_id: str = "client-1"
    client_secret: str = "secret-1"
    kid: str = "key-1"
    key: RSAKey = field(default_factory=_new_key)
    grants: dict[str, _Grant] = field(default_factory=dict)
    token_calls: list[dict[str, str]] = field(default_factory=list)
    token_headers: list[dict[str, str]] = field(default_factory=list)
    discovery_calls: int = 0
    jwks_calls: int = 0
    path_prefix: str = ""
    # Test configuration knobs
    token_error: str | None = None
    id_token_overrides: dict[str, Any] = field(default_factory=dict)
    drop_id_token_claims: tuple[str, ...] = ()
    signing_key: RSAKey | None = None
    auth_methods: tuple[str, ...] = ("client_secret_post",)
    forged_id_token: str | None = None
    jwks_uri: str | None = None
    response_override: (
        Callable[[LocalRequest], LocalResponse | None] | None
    ) = None

    def authorize(
        self,
        *,
        sub: str = "u-1",
        redirect_uri: str,
        nonce: str | None,
        code_challenge: str | None = None,
        email: str | None = "ann@example.com",
        email_verified: bool | str = True,
        name: str | None = "Ann",
        extra: dict[str, Any] | None = None,
    ) -> str:
        """Issue a one-use authorization code for the given claims."""
        claims: dict[str, Any] = {"sub": sub}
        if email is not None:
            claims["email"] = email
            claims["email_verified"] = email_verified
        if name is not None:
            claims["name"] = name
        claims.update(extra or {})
        code = f"code-{len(self.grants) + 1}"
        self.grants[code] = _Grant(
            claims, self.client_id, redirect_uri, nonce, code_challenge
        )
        return code

    def discovery(self) -> dict[str, Any]:
        base = self.issuer.rstrip("/")
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{base}/authorize",
            "token_endpoint": f"{base}/token",
            "jwks_uri": self.jwks_uri or f"{base}/jwks",
            "userinfo_endpoint": f"{base}/userinfo",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "scopes_supported": ["openid", "email", "profile"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": list(self.auth_methods),
        }

    def id_token(self, grant: _Grant) -> str:
        if self.forged_id_token is not None:
            return self.forged_id_token
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": grant.client_id,
            "iat": now,
            "exp": now + 3600,
            **grant.claims,
        }
        if grant.nonce is not None:
            claims["nonce"] = grant.nonce
        claims.update(self.id_token_overrides)
        for name in self.drop_id_token_claims:
            claims.pop(name, None)
        return jwt.encode(
            {"alg": "RS256", "kid": self.kid},
            claims,
            self.signing_key or self.key,
        )

    @staticmethod
    def _error(code: str, status: int = 400) -> LocalResponse:
        return LocalResponse.json_body({"error": code}, status=status)

    def _token(
        self, form: dict[str, str], authorization: str | None
    ) -> LocalResponse:
        if authorization is not None:
            if "client_secret_basic" not in self.auth_methods:
                return self._error("invalid_client", 401)
            scheme, _, encoded = authorization.partition(" ")
            user, _, password = (
                base64.b64decode(encoded).decode().partition(":")
            )
            if scheme.lower() != "basic":
                return self._error("invalid_client", 401)
            form = {
                **form,
                "client_id": unquote_plus(user),
                "client_secret": unquote_plus(password),
            }
        elif "client_secret_post" not in self.auth_methods:
            return self._error("invalid_client", 401)
        self.token_calls.append(form)
        if self.token_error is not None:
            return self._error(self.token_error)
        if form.get("grant_type") != "authorization_code":
            return self._error("unsupported_grant_type")
        if (
            form.get("client_id") != self.client_id
            or form.get("client_secret") != self.client_secret
        ):
            return self._error("invalid_client", 401)
        grant = self.grants.get(form.get("code", ""))
        if (
            grant is None
            or grant.used
            or grant.redirect_uri != form.get("redirect_uri")
        ):
            return self._error("invalid_grant")
        if grant.challenge is not None and (
            code_challenge(form.get("code_verifier", "")) != grant.challenge
        ):
            return self._error("invalid_grant")
        grant.used = True
        return LocalResponse.json_body(
            {
                "access_token": f"access-{form['code']}",
                "expires_in": 3599,
                "id_token": self.id_token(grant),
                "scope": "openid email profile",
                "token_type": "Bearer",
            }
        )

    def handle(self, request: LocalRequest) -> LocalResponse:
        if self.response_override is not None:
            overridden = self.response_override(request)
            if overridden is not None:
                return overridden
        path = request.path
        if self.path_prefix:
            path = (
                path.removeprefix(self.path_prefix).replace("//", "/") or "/"
            )
        if request.method == "GET":
            if path == "/.well-known/openid-configuration":
                self.discovery_calls += 1
                return LocalResponse.json_body(self.discovery())
            if path == "/jwks":
                self.jwks_calls += 1
                return LocalResponse.json_body(
                    {"keys": [self.key.as_dict(private=False)]}
                )
        if request.method == "POST" and path == "/token":
            self.token_headers.append(dict(request.headers))
            raw = parse_qs(request.body.decode("utf-8"))
            return self._token(
                {k: v[0] for k, v in raw.items()},
                request.headers.get("authorization"),
            )
        return LocalResponse.json_body({"error": "not_found"}, status=404)


@dataclass(slots=True)
class LocalGitHub:
    """Configurable GitHub OAuth + API provider served over real local TLS."""

    client_id: str = "gh-client"
    client_secret: str = "gh-secret"
    user: dict[str, Any] = field(
        default_factory=lambda: {
            "id": 4242,
            "login": "ann",
            "name": "Ann",
            "email": None,
        }
    )
    emails: Any = field(
        default_factory=lambda: [
            {
                "email": "ann@example.com",
                "primary": True,
                "verified": True,
                "visibility": "private",
            },
            {
                "email": "ann@old.example.com",
                "primary": False,
                "verified": True,
                "visibility": None,
            },
        ]
    )
    grants: dict[str, tuple[str, str]] = field(default_factory=dict)
    token_requests: list[LocalRequest] = field(default_factory=list)
    api_requests: list[LocalRequest] = field(default_factory=list)
    token_error: str | None = None
    api_status: int = 200
    response_override: (
        Callable[[LocalRequest], LocalResponse | None] | None
    ) = None

    def authorize(self, *, redirect_uri: str, challenge: str) -> str:
        code = f"gh-code-{len(self.grants) + 1}"
        self.grants[code] = (redirect_uri, challenge)
        return code

    def _token(self, request: LocalRequest) -> LocalResponse:
        self.token_requests.append(request)
        form = {
            k: v[0] for k, v in parse_qs(request.body.decode("utf-8")).items()
        }
        if self.token_error is not None:
            return LocalResponse.json_body({"error": self.token_error})
        found = self.grants.get(form.get("code", ""))
        if (
            form.get("client_id") != self.client_id
            or form.get("client_secret") != self.client_secret
            or found is None
            or found[0] != form.get("redirect_uri")
            or found[1] != code_challenge(form.get("code_verifier", ""))
        ):
            return LocalResponse.json_body({"error": "bad_verification_code"})
        del self.grants[form["code"]]
        body = {
            "access_token": "gho_token",
            "scope": "read:user,user:email",
            "token_type": "bearer",
        }
        if "application/json" in request.headers.get("accept", ""):
            return LocalResponse.json_body(body)
        return LocalResponse(
            status=200,
            body=urlencode(body).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def _api(self, request: LocalRequest) -> LocalResponse:
        self.api_requests.append(request)
        if request.headers.get("authorization") != "Bearer gho_token":
            return LocalResponse.json_body(
                {"message": "Bad credentials"}, status=401
            )
        if self.api_status != 200:
            return LocalResponse.json_body(
                {"message": "no"}, status=self.api_status
            )
        if request.path == "/user":
            return LocalResponse.json_body(self.user)
        if request.path == "/user/emails":
            return LocalResponse.json_body(self.emails)
        return LocalResponse.json_body({"message": "Not Found"}, status=404)

    def handle(self, request: LocalRequest) -> LocalResponse:
        if self.response_override is not None:
            overridden = self.response_override(request)
            if overridden is not None:
                return overridden
        if (
            request.host == "github.com"
            and request.method == "POST"
            and request.path == "/login/oauth/access_token"
        ):
            return self._token(request)
        if request.host == "api.github.com" and request.method == "GET":
            return self._api(request)
        return LocalResponse.json_body({"message": "Not Found"}, status=404)


@asynccontextmanager
async def serve_oidc(
    tmp_path: Path,
    idp: LocalOIDC | None = None,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    """Serve `idp` over real local TLS and yield (idp, transport)."""
    provider_idp = idp or LocalOIDC()
    async with serve_local_tls(tmp_path, provider_idp.handle) as (
        _base,
        _port,
        _ca,
        transport,
    ):
        yield provider_idp, transport


@asynccontextmanager
async def serve_github(
    tmp_path: Path,
    idp: LocalGitHub | None = None,
) -> AsyncIterator[tuple[LocalGitHub, LoopbackRoutingTransport]]:
    """Serve `idp` over real local TLS and yield (idp, transport)."""
    provider_idp = idp or LocalGitHub()
    async with serve_local_tls(tmp_path, provider_idp.handle) as (
        _base,
        _port,
        _ca,
        transport,
    ):
        yield provider_idp, transport


async def oidc_login(
    idp: LocalOIDC,
    provider: Any,
    *,
    redirect_uri: str = "https://app.example.test/oauth/sso/callback",
    with_nonce: bool = True,
    **claims: Any,
) -> ProviderIdentity:
    """Run start -> authorize -> identify against a local OIDC provider."""
    start = await provider.start(redirect_uri)
    code = idp.authorize(
        redirect_uri=redirect_uri,
        nonce=start.nonce if with_nonce else None,
        code_challenge=code_challenge(start.code_verifier),
        extra=claims,
    )
    return await provider.identify(
        OAuthProof(
            code=code,
            redirect_uri=redirect_uri,
            nonce=start.nonce,
            code_verifier=start.code_verifier,
        )
    )

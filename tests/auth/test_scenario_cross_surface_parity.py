"""End-to-end public-API scenarios for Dimension 5 (Cross-Surface Parity):
FastAPI <-> Starlette (AUTH-66), Auth <-> Admin <-> MCP (AUTH-67),
CLI <-> Python keys (AUTH-68), and LoginThrottle <-> MongoThrottle (AUTH-69)."""

import asyncio
import base64
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any

import httpx2
import pytest
from fastapi import Depends, FastAPI, WebSocket
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.types import Message

from beanie import Document
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    BearerTransport,
    CookieTransport,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    JWTStrategy,
    LoginThrottle,
    MFARealm,
    MongoThrottle,
    PasswordHasher,
    RequestInfo,
    RightsSettings,
    SessionStrategy,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.keys import KeyRing, SigningKey
from beanie.auth.starlette import (
    StarletteBackend,
    add_beanie_error_handlers,
    on_error,
    requires,
)
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Right,
    RunMode,
)
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin.embedded import resolver_from_auth
from beanie.platform.mcp import McpConfig
from tests.support.auth_providers import (
    DEFAULT_START,
    MovableClock,
    ProviderClock,
)
from tests.support.database import init
from tests.support.mcp import connected, serving
from tests.support.process import REPOSITORY
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
NEW_PASSWORD = "a brand new long enough password"
NEWER_PASSWORD = "a third brand new long enough password"
SECRET = "f secret of at least 32 bytes, ok!"


# ---- File-local Document models ----------------------------------------------


class ParityUser(User):
    class Settings:
        name = "scenario_parity_users"


class ParityIdentifier(Identifier):
    class Settings:
        name = "scenario_parity_identifiers"
        indexes = Identifier.Settings.indexes


class ParityToken(Token):
    class Settings:
        name = "scenario_parity_tokens"
        indexes = Token.Settings.indexes


class ParityOrder(Document):
    item: str

    class Settings:
        name = "parity_orders"


class ParitySecret(Document):
    note: str

    class Settings:
        name = "parity_secrets"


# ---- AUTH-66 -----------------------------------------------------------------


async def test_fastapi_and_starlette_parity_errors_headers_and_websocket_origin() -> (
    None
):
    """AUTH-66: FastAPIAuth and StarletteBackend return identical status codes,
    WWW-Authenticate / Retry-After headers, error bodies, and WebSocket
    same-origin / cross-origin cookie handshake decisions."""
    host = "app.example.test"
    same_origin = f"https://{host}"
    cross_origin = "https://evil.example.test"
    clock = ProviderClock(DEFAULT_START)

    def make_auth() -> Auth[ParityUser]:
        return Auth(
            user_model=ParityUser,
            identifier_model=ParityIdentifier,
            token_model=ParityToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            throttle=LoginThrottle(
                per_user=1, window=600, clock=clock.monotonic
            ),
            rights=RightsSettings(
                roles=[
                    AccessRole(
                        name="reader",
                        rights={Right.READ},
                        collections=Collections.ALL,
                    ),
                    AccessRole(
                        name="editor",
                        rights={Right.READ, Right.EDIT},
                        collections=Collections.ALL,
                    ),
                ]
            ),
            tokens=TokenSettings(
                backends=[
                    Backend(
                        CookieTransport("beanie_session"), SessionStrategy()
                    ),
                    Backend(BearerTransport(), TokenStrategy()),
                    Backend(BasicTransport(), BasicStrategy()),
                ]
            ),
            mfa=MFARealm.disabled(),
            clock=clock.now,
        )

    fa_auth = make_auth()
    st_auth = make_auth()

    fa = FastAPIAuth(fa_auth)
    fa_app = FastAPI()
    add_beanie_error_handlers(fa_app)

    @fa_app.get("/read")
    async def fa_read(
        user: Annotated[ParityUser, Depends(fa.require(Right.READ))],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    @fa_app.get("/edit")
    async def fa_edit(
        user: Annotated[ParityUser, Depends(fa.require(Right.EDIT))],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    @fa_app.post("/action")
    async def fa_action(
        user: Annotated[ParityUser, Depends(fa.current_user())],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    @fa_app.websocket("/ws-req")
    async def fa_ws_req(
        websocket: WebSocket,
        user: Annotated[ParityUser, Depends(fa.require(Right.READ))],
    ) -> None:
        await websocket.accept()
        await websocket.send_text(str(user.id))
        await websocket.close()

    @fa_app.websocket("/ws-edit")
    async def fa_ws_edit(
        websocket: WebSocket,
        user: Annotated[ParityUser, Depends(fa.require(Right.EDIT))],
    ) -> None:
        await websocket.accept()
        await websocket.send_text(str(user.id))
        await websocket.close()

    @fa_app.websocket("/ws-cur")
    async def fa_ws_cur(
        websocket: WebSocket,
        user: Annotated[ParityUser, Depends(fa.current_user())],
    ) -> None:
        await websocket.accept()
        await websocket.send_text(str(user.id))
        await websocket.close()

    @requires(Right.READ)
    def st_read(request: Request) -> JSONResponse:
        return JSONResponse({"id": request.user.identity})

    @requires(Right.EDIT)
    def st_edit(request: Request) -> JSONResponse:
        return JSONResponse({"id": request.user.identity})

    @requires(Right.READ)
    def st_action(request: Request) -> JSONResponse:
        return JSONResponse({"id": request.user.identity})

    @requires(Right.READ)
    async def st_ws_req(request: WebSocket) -> None:
        await request.accept()
        await request.send_text(request.user.identity)
        await request.close()

    @requires(Right.EDIT)
    async def st_ws_edit(request: WebSocket) -> None:
        await request.accept()
        await request.send_text(request.user.identity)
        await request.close()

    async def st_ws_cur(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text(websocket.user.identity)
        await websocket.close()

    st_app = Starlette(
        routes=[
            Route("/read", st_read, methods=["GET"]),
            Route("/edit", st_edit, methods=["GET"]),
            Route("/action", st_action, methods=["POST"]),
            WebSocketRoute("/ws-req", st_ws_req),
            WebSocketRoute("/ws-edit", st_ws_edit),
            WebSocketRoute("/ws-cur", st_ws_cur),
        ],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(st_auth),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(st_app)

    async def ws_handshake(
        app: Any, path: str, headers: list[tuple[bytes, bytes]]
    ) -> list[Message]:
        messages: list[Message] = []

        async def receive() -> Message:
            await asyncio.sleep(0)
            return {"type": "websocket.connect"}

        async def send(message: Message) -> None:
            await asyncio.sleep(0)
            messages.append(message)

        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "wss",
            "server": (host, 443),
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"host", host.encode()), *headers],
            "subprotocols": [],
        }
        await app(scope, receive, send)
        return messages

    def assert_same_http(
        fa_resp: httpx2.Response,
        st_resp: httpx2.Response,
        *,
        status: int,
        code: str,
        check_www_auth: bool = False,
        check_retry_after: bool = False,
    ) -> None:
        assert fa_resp.status_code == status
        assert st_resp.status_code == status
        assert fa_resp.json() == st_resp.json()
        detail = fa_resp.json()["detail"]
        assert set(detail) == {"message", "hint", "code"}
        assert isinstance(detail["message"], str)
        assert detail["message"].strip()
        assert isinstance(detail["hint"], str)
        assert detail["hint"].strip()
        assert detail["code"] == code
        if check_www_auth:
            assert (
                fa_resp.headers["www-authenticate"]
                == st_resp.headers["www-authenticate"]
            )
            assert fa_resp.headers["www-authenticate"].strip()
        if check_retry_after:
            assert (
                fa_resp.headers["retry-after"]
                == st_resp.headers["retry-after"]
            )

    async with init(*fa_auth.models):
        ann = await fa_auth.register(
            identifiers={"email": "ann66@example.com"},
            password=PASSWORD,
            roles=["reader"],
        )
        web_issued = await fa_auth.login(ann, policy="web")
        api_issued = await fa_auth.login(ann, policy="api")
        assert isinstance(web_issued, Issued)
        assert isinstance(api_issued, Issued)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=fa_app),
                base_url=same_origin,
            ) as fa_client,
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=st_app),
                base_url=same_origin,
            ) as st_client,
        ):
            # 1. Missing credential -> 401
            assert_same_http(
                await fa_client.get("/read"),
                await st_client.get("/read"),
                status=401,
                code="unauthenticated",
                check_www_auth=True,
            )

            # 2. Invalid Bearer token -> 401 Bearer error="invalid_token"
            fa_bad = await fa_client.get(
                "/read", headers={"authorization": "Bearer invalid-token"}
            )
            st_bad = await st_client.get(
                "/read", headers={"authorization": "Bearer invalid-token"}
            )
            assert_same_http(
                fa_bad,
                st_bad,
                status=401,
                code="unauthenticated",
                check_www_auth=True,
            )
            assert (
                'error="invalid_token"' in fa_bad.headers["www-authenticate"]
            )

            # 3. Insufficient right -> 403 not_allowed
            auth_hdr = {"authorization": f"Bearer {api_issued.token}"}
            assert_same_http(
                await fa_client.get("/edit", headers=auth_hdr),
                await st_client.get("/edit", headers=auth_hdr),
                status=403,
                code="not_allowed",
            )

            # 4. Missing CSRF header on POST -> 403 csrf
            cookie_hdr_map = {
                "cookie": f"{fa_auth.cookie_name}={web_issued.token}"
            }
            assert_same_http(
                await fa_client.post("/action", headers=cookie_hdr_map),
                await st_client.post("/action", headers=cookie_hdr_map),
                status=403,
                code="csrf",
            )

            # 5. Throttled Basic login -> 429 + identical ceiling-rounded Retry-After
            # Advance by 0.6s after the first failed attempt so remaining wait is
            # 599.4s: int/floor/round all yield 599, only ceiling yields 600.
            bad_basic = base64.b64encode(
                b"ann66@example.com:wrong-password"
            ).decode()
            basic_hdr = {"authorization": f"Basic {bad_basic}"}
            await fa_client.get("/read", headers=basic_hdr)
            await st_client.get("/read", headers=basic_hdr)
            clock.advance(0.6)
            fa_429 = await fa_client.get("/read", headers=basic_hdr)
            st_429 = await st_client.get("/read", headers=basic_hdr)
            assert_same_http(
                fa_429,
                st_429,
                status=429,
                code="too_many_attempts",
                check_retry_after=True,
            )
            assert int(fa_429.headers["retry-after"]) == 600

        # 6. WebSocket: valid same-origin cookie accepted; cross-origin, missing
        # Origin, unauthenticated, and insufficient-right handshakes refused.
        def assert_ws_closed(messages: list[Message]) -> None:
            assert [m["type"] for m in messages] == ["websocket.close"]
            assert messages[0].get("code") in (1000, 1008)

        cookie_hdr = (
            b"cookie",
            f"{fa_auth.cookie_name}={web_issued.token}".encode(),
        )
        for ws_path in ("/ws-req", "/ws-cur"):
            fa_ok = await ws_handshake(
                fa_app,
                ws_path,
                [cookie_hdr, (b"origin", same_origin.encode())],
            )
            st_ok = await ws_handshake(
                st_app,
                ws_path,
                [cookie_hdr, (b"origin", same_origin.encode())],
            )
            assert [m["type"] for m in fa_ok] == [
                "websocket.accept",
                "websocket.send",
                "websocket.close",
            ]
            assert [m["type"] for m in st_ok] == [
                "websocket.accept",
                "websocket.send",
                "websocket.close",
            ]
            assert fa_ok[1]["text"] == str(ann.id)
            assert st_ok[1]["text"] == str(ann.id)

            # Cross-origin cookie handshake refused
            assert_ws_closed(
                await ws_handshake(
                    fa_app,
                    ws_path,
                    [cookie_hdr, (b"origin", cross_origin.encode())],
                )
            )
            assert_ws_closed(
                await ws_handshake(
                    st_app,
                    ws_path,
                    [cookie_hdr, (b"origin", cross_origin.encode())],
                )
            )

            # Missing Origin header on cookie WebSocket refused
            assert_ws_closed(await ws_handshake(fa_app, ws_path, [cookie_hdr]))
            assert_ws_closed(await ws_handshake(st_app, ws_path, [cookie_hdr]))

        # Unauthenticated WebSocket on protected route refused on both apps
        assert_ws_closed(await ws_handshake(fa_app, "/ws-req", []))
        assert_ws_closed(await ws_handshake(st_app, "/ws-req", []))

        # Insufficient right (reader on Right.EDIT) refused on both apps
        assert_ws_closed(
            await ws_handshake(
                fa_app,
                "/ws-edit",
                [cookie_hdr, (b"origin", same_origin.encode())],
            )
        )
        assert_ws_closed(
            await ws_handshake(
                st_app,
                "/ws-edit",
                [cookie_hdr, (b"origin", same_origin.encode())],
            )
        )


# ---- AUTH-67 -----------------------------------------------------------------


async def test_auth_admin_mcp_cross_surface_throttle_token_narrowing_and_revocation() -> (
    None
):
    """AUTH-67: shared MongoThrottle locks /admin/login with 429; narrowed API
    token allows orders query and refuses secrets and delete on both MCP and
    Admin; default set_password keeps API token alive while full revoke kills it."""
    async with init(
        ParityOrder, ParitySecret, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        db = handle.database
        await ParityOrder(item="widget").insert()
        await ParitySecret(note="top-secret").insert()

        mcp_cfg = McpConfig(run=RunMode.SERVER, mode=Mode.FULL)
        async with serving(
            db,
            mcp_cfg,
            MemoryAudit(),
            models=[ParityOrder, ParitySecret],
        ) as (mcp_url, accounts):
            throttle = MongoThrottle(db, per_user=2, window=600)
            # Server-mode Admin app sharing MongoThrottle for /login 429 check.
            admin_login_app = create_admin_app(
                AdminConfig(run=RunMode.SERVER, secret=SECRET),
                database=db,
                limiter=throttle,
                models=[ParityOrder, ParitySecret],
            )

            reader_role = AccessRole(
                name="orders_reader",
                rights=frozenset({Right.READ, Right.QUERY}),
                collections=Collections.ALL,
            )
            await accounts.create_role(reader_role)
            await accounts.create_user(
                "ann", [reader_role.name], password=PASSWORD
            )
            ann_user = await accounts.auth.find_user("username", "ann")
            assert ann_user is not None

            # Embedded-mode Admin app wired with resolver_from_auth over the
            # same Auth token/user collections (with BearerTransport enabled).
            site_auth: Auth[Any] = Auth(
                user_model=accounts.auth.user_model,
                identifier_model=accounts.auth.identifier_model,
                token_model=accounts.auth.token_model,
                identifiers=[Identifiers.username(min_length=1)],
                tokens=TokenSettings(
                    prefixes=accounts.auth.prefixes,
                    backends=[Backend(BearerTransport(), TokenStrategy())],
                ),
                rights=RightsSettings(roles=[reader_role]),
                mfa=MFARealm.disabled(),
                database=db,
            )
            admin_embedded_app = create_admin_app(
                AdminConfig(run=RunMode.EMBEDDED, secret=SECRET),
                database=db,
                auth=resolver_from_auth(site_auth),
                limiter=throttle,
                models=[ParityOrder, ParitySecret],
            )

            # Narrowed API token: READ_ONLY, READ+QUERY, collections=[Name("parity_orders")]
            narrow_secret, _ = await accounts.create_token(
                "ann",
                "narrow",
                mode=Mode.READ_ONLY,
                rights={Right.READ, Right.QUERY},
                collections=(Name("parity_orders"),),
            )

            # Step 1: exhaust 2 failed logins on shared MongoThrottle for ASGI
            # client loopback IP, then POST /login on Admin -> 429 + Retry-After.
            assert (
                getattr(await throttle.attempt("ann", LOCALHOST), "seconds", 0)
                == 0
            )
            assert (
                getattr(await throttle.attempt("ann", LOCALHOST), "seconds", 0)
                == 0
            )
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=admin_login_app),
                base_url="https://example.test",
            ) as login_client:
                login_page = await login_client.get("/login")
                assert login_page.status_code == 200
                csrf_match = re.search(
                    r'<meta name="csrf-token" content="([^"]+)"',
                    login_page.text,
                )
                assert csrf_match is not None
                r_login = await login_client.post(
                    "/login",
                    data={"username": "ann", "password": PASSWORD},
                    headers={"x-csrf-token": csrf_match.group(1)},
                )
                assert r_login.status_code == 429
                assert int(r_login.headers["retry-after"]) >= 1

            # Step 2a: Embedded Admin accepts narrow_secret on /c/parity_orders
            # and refuses /c/parity_secrets with 403/404 (never 401).
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=admin_embedded_app),
                base_url="https://example.test",
            ) as admin_client:
                r_ord = await admin_client.get(
                    "/c/parity_orders",
                    headers={"authorization": f"Bearer {narrow_secret}"},
                )
                assert r_ord.status_code == 200
                assert "widget" in r_ord.text

                r_sec = await admin_client.get(
                    "/c/parity_secrets",
                    headers={"authorization": f"Bearer {narrow_secret}"},
                )
                assert r_sec.status_code in (403, 404)

            # Step 2: MCP query on parity_orders succeeds, secrets and delete are refused.
            async with connected(mcp_url, narrow_secret) as mcp_client:
                res_orders = await mcp_client.call_tool(
                    "query", {"collection": "parity_orders", "pipeline": []}
                )
                data_orders = json.loads(res_orders.content[0].text)
                assert data_orders["ok"] is True

                res_secrets = await mcp_client.call_tool(
                    "query", {"collection": "parity_secrets", "pipeline": []}
                )
                data_secrets = json.loads(res_secrets.content[0].text)
                assert data_secrets["ok"] is False

                res_del = await mcp_client.call_tool(
                    "change",
                    {
                        "way": "query",
                        "step": "delete",
                        "collection": "parity_orders",
                        "filter": {"item": "widget"},
                    },
                )
                data_del = json.loads(res_del.content[0].text)
                assert data_del["ok"] is False

            # Step 3a: default set_password keeps API tokens alive -> MCP query still works.
            await accounts.auth.set_password(ann_user, NEW_PASSWORD)
            async with connected(mcp_url, narrow_secret) as mcp_client:
                res_after = await mcp_client.call_tool(
                    "query", {"collection": "parity_orders", "pipeline": []}
                )
                assert json.loads(res_after.content[0].text)["ok"] is True

            # Step 3b: set_password with revoke=("session", "access", "refresh", "api") kills API token -> 401.
            await accounts.auth.set_password(
                ann_user,
                NEWER_PASSWORD,
                revoke=("session", "access", "refresh", "api"),
            )
            async with httpx2.AsyncClient() as raw_http:
                r_revoked = await raw_http.post(
                    mcp_url,
                    headers={"authorization": f"Bearer {narrow_secret}"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                )
                assert r_revoked.status_code == 401


# ---- AUTH-68 -----------------------------------------------------------------


async def test_cli_keys_new_and_python_signing_key_parity_across_algorithms() -> (
    None
):
    """AUTH-68: `beanie auth keys new --alg <alg> --kid k1` for ES256, Ed25519,
    and RS256 produces PEMs that load with matching alg/kid/can_sign and sign
    JWTs that verify identically to Python-generated SigningKey instances."""
    beanie_bin = str(Path(sys.executable).with_name("beanie"))
    for alg in ("ES256", "Ed25519", "RS256"):
        proc = subprocess.run(
            [
                beanie_bin,
                "auth",
                "keys",
                "new",
                "--alg",
                alg,
                "--kid",
                "k1",
            ],
            cwd=REPOSITORY,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        cli_key = SigningKey.from_pem(proc.stdout, kid="k1")
        py_key = SigningKey.generate(alg, kid="k1")

        assert cli_key.alg == py_key.alg == alg
        assert cli_key.kid == py_key.kid == "k1"
        assert cli_key.can_sign is True
        assert py_key.can_sign is True

        for key in (cli_key, py_key):
            auth = Auth(
                user_model=ParityUser,
                identifier_model=ParityIdentifier,
                token_model=ParityToken,
                identifiers=[Identifiers.email()],
                hasher=PasswordHasher(scrypt_n=2**12),
                tokens=TokenSettings(
                    policies={"mobile": AccessRefresh(access_format="jwt")},
                    jwt=JWTConfig(
                        keys=KeyRing(key),
                        issuer="https://app.test",
                        audience="api",
                    ),
                    backends=[Backend(BearerTransport(), JWTStrategy())],
                ),
                mfa=MFARealm.disabled(),
            )
            async with init(*auth.models):
                u = await auth.register(
                    identifiers={"email": f"{alg.lower()}@example.com"},
                    password=PASSWORD,
                )
                issued = await auth.login(u, policy="mobile")
                ident = await auth.identify(
                    RequestInfo(
                        headers={"authorization": f"Bearer {issued.token}"}
                    )
                )
                assert ident.principal is not None
                assert ident.principal.user.id == u.id


# ---- AUTH-69 -----------------------------------------------------------------


async def test_memory_and_mongo_throttle_parity_lockouts_folding_ipv6_and_clear() -> (
    None
):
    """AUTH-69: LoginThrottle and MongoThrottle enforce identical pair lock,
    address lock, distributed slowdown, NFKC/casefold folding, IPv4-mapped IPv6,
    IPv6 /64 grouping, and succeeded() clearing pair while keeping address count."""
    clock = MovableClock(DEFAULT_START)
    mono = [1000.0]

    async with init(ParityUser) as handle:
        mem = LoginThrottle(
            per_user=3,
            per_address=5,
            window=600,
            slow_delay=2,
            clock=lambda: mono[0],
        )
        db_throttle = MongoThrottle(
            handle.database,
            per_user=3,
            per_address=5,
            window=600,
            slow_delay=2,
            clock=clock,
        )

        async def attempt_both(name: str, addr: str) -> tuple[str, str]:
            out: list[str] = []
            for th in (mem, db_throttle):
                res = th.attempt(name, addr)
                val = await res if hasattr(res, "__await__") else res
                out.append(
                    "locked" if getattr(val, "seconds", 0) > 0 else "ok"
                )
            return out[0], out[1]

        async def succeed_both(name: str) -> None:
            for th in (mem, db_throttle):
                res = th.succeeded(name)
                if hasattr(res, "__await__"):
                    await res

        # 1. NFKC/casefold name folding + IPv4-mapped IPv6 equivalence:
        # "Alice", "ALICE", and "alice" from 10.0.0.5 / ::ffff:10.0.0.5 share 1 counter.
        assert await attempt_both("Alice", "10.0.0.5") == ("ok", "ok")
        assert await attempt_both("ALICE", "::ffff:10.0.0.5") == ("ok", "ok")
        assert await attempt_both("alice", "10.0.0.5") == ("ok", "ok")
        assert await attempt_both("ALICE", "::ffff:10.0.0.5") == (
            "locked",
            "locked",
        )

        # German sharp-s casefold parity: "straße" == "STRASSE".
        assert await attempt_both("straße", "10.0.0.6") == ("ok", "ok")
        assert await attempt_both("STRASSE", "10.0.0.6") == ("ok", "ok")
        assert await attempt_both("strasse", "10.0.0.6") == ("ok", "ok")
        assert await attempt_both("straße", "10.0.0.6") == ("locked", "locked")

        # 2. succeeded() clears pair count while preserving address count.
        await succeed_both("alice")
        # 10.0.0.5 already had 3 failures (per_address=5), so 2 more ok, 3rd locks address!
        assert await attempt_both("alice", "10.0.0.5") == ("ok", "ok")
        assert await attempt_both("bob", "10.0.0.5") == ("ok", "ok")
        assert await attempt_both("carol", "10.0.0.5") == ("locked", "locked")

        # 3. IPv6 /64 grouping: distinct host suffixes in same /64 share address bucket.
        for idx in range(5):
            assert await attempt_both(
                f"u{idx}", f"2001:db8:abcd:1::{idx + 1}"
            ) == ("ok", "ok")
        assert await attempt_both("u99", "2001:db8:abcd:1::ff") == (
            "locked",
            "locked",
        )

        # 4. Distributed per-user slowdown across distinct IPs (slow_delay=2):
        # 3 distinct IPs reach per_user=3; the 4th distinct IP is slowed by 2s on both backends.
        for idx in range(3):
            assert await attempt_both(
                "distributed-user", f"10.0.2.{idx + 1}"
            ) == ("ok", "ok")
        mem_slow = mem.attempt("distributed-user", "10.0.2.99")
        stored_slow = await db_throttle.attempt(
            "distributed-user", "10.0.2.99"
        )
        assert getattr(mem_slow, "seconds", 0) == pytest.approx(2.0, abs=0.05)
        assert getattr(stored_slow, "seconds", 0) == pytest.approx(
            2.0, abs=0.05
        )

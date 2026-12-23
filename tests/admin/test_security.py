"""Feature tests for admin security middleware: start key, Host check, CSRF, Origin, CSP, HSTS, and mounting."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie.auth.csrf import csrf_token as auth_csrf_token
from beanie.notebook import NotebookLimits
from beanie.platform.access import describe_error
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._security import Guard, KeyAuth, csrf_token
from tests.support.admin import KEY, LOCAL_COOKIE, AdminClient
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

EXPECTED_HEADERS = (
    "content-security-policy",
    "x-content-type-options",
    "referrer-policy",
    "x-frame-options",
    "cross-origin-opener-policy",
    "permissions-policy",
)


def _add_echo(client: AdminClient) -> None:
    @client.app.post("/api/v1/echo")
    def echo() -> dict[str, bool]:
        return {"changed": True}


@pytest.mark.parametrize(
    "path", ["/", "/static/admin.css", "/api/v1/status", "/nothing-here"]
)
async def test_routes_require_start_key_except_health(
    make_client: Callable[..., Any], path: str
) -> None:
    client = await make_client(signed_in=False)
    response = await client.get(path)
    assert response.status_code == 401
    assert "key" in response.text
    assert (await client.get("/health")).status_code == 200


async def test_first_visit_with_key_sets_strict_cookie_and_strips_query(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(signed_in=False)
    response = await client.get(f"/?key={KEY}")
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{LOCAL_COOKIE}={KEY}")
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert "Path=/" in cookie
    assert KEY not in response.headers["location"]

    fresh = await make_client(signed_in=False)
    on_api = await fresh.get(f"/api/v1/status?key={KEY}")
    assert on_api.status_code == 303
    assert on_api.headers["location"] == "/api/v1/status"


async def test_wrong_key_or_cookie_is_refused(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(signed_in=False)
    assert (await client.get("/?key=wrong")).status_code == 401
    assert (await client.get("/?key=")).status_code == 401
    client.headers["Cookie"] = f"{LOCAL_COOKIE}=wrong"
    assert (await client.get("/")).status_code == 401
    client.headers["Cookie"] = "garbage;;;="
    assert (await client.get("/")).status_code == 401


@pytest.mark.parametrize(
    "host_kind", ["ipv4", "ipv4_port", "localhost", "ipv6"]
)
async def test_loopback_hosts_are_accepted(
    make_client: Callable[..., Any], host_kind: str
) -> None:
    port = closed_port()
    hosts = {
        "ipv4": LOCALHOST,
        "ipv4_port": f"{LOCALHOST}:{port}",
        "localhost": "localhost",
        "ipv6": f"[::1]:{port}",
    }
    client = await make_client(host=hosts[host_kind])
    assert (await client.get("/health")).status_code == 200


@pytest.mark.parametrize(
    "host",
    ["evil.example", "127.0.0.1.evil.example", ""],
)
async def test_foreign_hosts_are_refused_with_421_even_for_health(
    make_client: Callable[..., Any], host: str
) -> None:
    client = await make_client()
    client.headers["Host"] = host
    assert (await client.get("/health")).status_code == 421


async def test_csrf_token_matches_beanie_auth_and_protects_mutations(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    _add_echo(client)
    assert csrf_token(KEY) == auth_csrf_token(KEY)
    assert csrf_token(KEY) != KEY

    html = (await client.get("/")).text
    assert f'name="csrf-token" content="{auth_csrf_token(KEY)}"' in html
    assert KEY not in html
    assert (await client.get("/api/v1/status")).status_code == 200

    assert (await client.post("/api/v1/echo")).status_code == 403
    assert (
        await client.post("/api/v1/echo", headers={"X-CSRF-Token": "nope"})
    ).status_code == 403
    assert (
        await client.post("/api/v1/echo", headers={"X-CSRF-Token": KEY})
    ).status_code == 403
    assert (
        await client.post(
            "/api/v1/echo",
            headers={
                "X-CSRF-Token": auth_csrf_token(KEY),
                "Origin": f"http://{LOCALHOST}",
            },
        )
    ).status_code == 200


async def test_origin_scheme_port_and_cross_site_checks_refuse_foreign_posts(
    make_client: Callable[..., Any],
) -> None:
    port = closed_port()
    other_port = closed_port()
    host = f"{LOCALHOST}:{port}"
    same_origin = f"http://{host}"
    client = await make_client(host=host)
    _add_echo(client)

    assert (
        await client.post(
            "/api/v1/echo",
            headers={
                "X-CSRF-Token": auth_csrf_token(KEY),
                "Origin": same_origin,
            },
        )
    ).status_code == 200

    wrong_scheme = await client.post(
        "/api/v1/echo",
        headers={
            "X-CSRF-Token": auth_csrf_token(KEY),
            "Origin": f"https://{host}",
        },
    )
    assert wrong_scheme.status_code == 403
    assert "cross-origin" in wrong_scheme.text

    for bad_headers in (
        {"Origin": "http://evil.example"},
        {"Origin": f"http://{LOCALHOST}:{other_port}"},
        {"Sec-Fetch-Site": "cross-site"},
        {"X-CSRF-Token": "wrong", "Origin": same_origin},
        {"X-CSRF-Token": "", "Origin": same_origin},
    ):
        merged = {"X-CSRF-Token": auth_csrf_token(KEY), **bad_headers}
        assert (
            await client.post("/api/v1/echo", headers=merged)
        ).status_code == 403


async def test_every_response_carries_security_headers_and_strict_csp(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    anonymous = await make_client(signed_in=False)
    _add_echo(client)
    wrong_host = await make_client()
    wrong_host.headers["Host"] = "evil.example"
    answers = [
        await client.get("/"),
        await client.get("/static/admin.css"),
        await client.get("/nothing-here"),
        await client.post("/api/v1/echo"),
        await anonymous.get("/"),
        await wrong_host.get("/"),
        await client.get("/health"),
    ]
    assert {r.status_code for r in answers} >= {200, 401, 403, 404, 421}
    for response in answers:
        for name in EXPECTED_HEADERS:
            assert name in response.headers, (response.status_code, name)
        assert response.headers["x-frame-options"] == "DENY"

    policy = answers[0].headers["content-security-policy"]
    assert "script-src 'self'" in policy
    assert "style-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "unsafe-inline" not in policy
    assert "unsafe-eval" not in policy


async def test_websockets_are_rejected(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, str]:
        await asyncio.sleep(0)
        return {"type": "websocket.connect"}

    async def send(msg: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(msg)

    await client.app(
        {"type": "websocket", "headers": [], "path": "/ws"}, receive, send
    )
    assert sent[0]["type"] == "websocket.close"


async def test_panel_works_mounted_under_path_prefix(
    scratch_db: AsyncDatabase[Any],
) -> None:
    admin = create_admin_app(AdminConfig(key=KEY), database=scratch_db)
    site = FastAPI()
    site.mount("/tools/admin", admin)
    async with (
        LifespanManager(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
        ) as client,
    ):
        first = await client.get(f"/tools/admin/?key={KEY}")
        assert first.status_code == 303
        assert first.headers["location"] == "/tools/admin/"
        assert "Path=/tools/admin" in first.headers["set-cookie"]
        page = await client.get(
            "/tools/admin/", headers={"Cookie": f"{LOCAL_COOKIE}={KEY}"}
        )
    assert page.status_code == 200
    assert 'href="/tools/admin/static/admin.css?v=' in page.text
    assert 'src="/tools/admin/static/htmx.min.js"' in page.text


def test_driver_error_message_hides_internal_details() -> None:
    error = OperationFailure(
        "not authorized, command { find: 'x', filter: { ssn: 1 } } on db-3",
        code=13,
        details={"codeName": "Unauthorized"},
    )
    shown = describe_error(error)
    assert "Unauthorized" in shown
    assert "ssn" not in shown
    assert "db-3" not in shown


async def test_hsts_header_sent_only_when_enabled() -> None:
    async def inner(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})

    for asked in (False, True):
        guard = Guard(inner, KeyAuth(KEY), hsts=asked, limits=NotebookLimits())
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=guard),
            base_url=f"http://{LOCALHOST}",
        ) as client:
            response = await client.get("/health")
        assert ("strict-transport-security" in response.headers) is asked
